# -*- coding: utf-8 -*-
"""解析 `oh -p --output-format json` 的 stdout（与后端 openharness_client 配合的单行 JSON 契约）。"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

_DECODER = json.JSONDecoder(strict=False)


def _unwrap_task_dict(obj: Dict[str, Any]) -> Dict[str, Any]:
    """兼容模型在完整 JSON 外再包一层 {"result": {...}} / {"data": {...}} 的情况（仅一层）。"""
    if any(k in obj for k in ("storyboard", "prompt_rewrite", "episodes")):
        return obj
    for key in ("result", "data"):
        inner = obj.get(key)
        if isinstance(inner, dict) and any(k in inner for k in ("storyboard", "prompt_rewrite", "episodes")):
            return inner
        if isinstance(inner, list) and len(inner) == 1 and isinstance(inner[0], dict) and any(k in inner[0] for k in ("storyboard", "prompt_rewrite", "episodes")):
            return inner[0]
    return obj


def _has_task_keys(value: Any, depth: int = 0) -> bool:
    if depth > 5:
        return False
    if isinstance(value, (list, tuple)):
        return any(_has_task_keys(v, depth + 1) for v in value)
    if not isinstance(value, dict):
        return False
    for k, v in value.items():
        if k in ("storyboard", "prompt_rewrite", "episodes"):
            return True
        if isinstance(v, (dict, list, tuple)) and _has_task_keys(v, depth + 1):
            return True
    return False


def _unclosed_json_state(raw: str) -> Tuple[int, bool]:
    """字符串感知的括号深度与未闭合字符串状态（用于区分 token 截断与纯文本/坏 JSON）。"""
    depth = 0
    in_str = False
    escape = False
    for ch in raw:
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth = max(0, depth - 1)
    return depth, in_str


def extract_task_json(text: str) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    raw = str(text or "").strip()
    diag: Dict[str, Any] = {"text_len": len(raw), "fenced": False, "had_prefix_text": False, "candidate_mode": ""}
    if not raw:
        diag["error"] = "result.text 为空"
        return None, diag

    # strict=False：容忍模型在六段提示词字符串值内输出的未转义换行/制表符等控制字符
    try:
        obj = json.loads(raw, strict=False)
        if isinstance(obj, dict):
            obj = _unwrap_task_dict(obj)
            diag["candidate_mode"] = "direct"
            return obj, diag
    except Exception:
        pass

    unfenced = raw
    if "```" in raw:
        block_matches = list(re.finditer(r"```(?:json|JSON)?\s*([\s\S]*?)```", raw))
        fallback_dict = None
        for bm in reversed(block_matches):
            block_text = bm.group(1).strip()
            try:
                bobj = json.loads(block_text, strict=False)
            except Exception:
                bobj = None
            if isinstance(bobj, dict):
                bobj = _unwrap_task_dict(bobj)
                if any(k in bobj for k in ("storyboard", "prompt_rewrite", "episodes")):
                    diag["fenced"] = True
                    diag["had_prefix_text"] = bool(raw[: bm.start()].strip())
                    diag["candidate_mode"] = "fence_block"
                    if "episodes" in bobj and "storyboard" not in bobj:
                        bobj = dict(bobj)
                        bobj["storyboard"] = {"episodes": bobj.pop("episodes")}
                    return bobj, diag
                if fallback_dict is None:
                    fallback_dict = (bobj, bm)
        if fallback_dict is not None:
            bobj, bm = fallback_dict
            diag["fenced"] = True
            diag["had_prefix_text"] = bool(raw[: bm.start()].strip())
            diag["candidate_mode"] = "fence_block_other"
            return bobj, diag

        unfenced = re.sub(r"```(?:json|JSON)?", "", raw).replace("```", "").strip()
        try:
            obj = json.loads(unfenced, strict=False)
            if isinstance(obj, dict):
                diag["fenced"] = True
                diag["candidate_mode"] = "unfence_direct"
                return _unwrap_task_dict(obj), diag
        except Exception:
            pass

    # 正向扫描：优先命中最外层完整任务 JSON（storyboard + prompt_rewrite），避免反向先抓到尾部小对象
    positions: List[int] = [m.start() for m in re.finditer(r'\{\s*"', unfenced)]
    flat_candidate = None
    other_candidate = None
    idx = 0
    while idx < len(positions):
        pos = positions[idx]
        idx += 1
        try:
            obj, end = _DECODER.raw_decode(unfenced, pos)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        target = _unwrap_task_dict(obj)
        if "storyboard" in target and "prompt_rewrite" in target:
            diag["had_prefix_text"] = bool(unfenced[:pos].strip())
            diag["candidate_mode"] = "raw_decode_task"
            diag["trailing_after_json"] = unfenced[pos + end :].strip()[:120]
            return target, diag
        if "episodes" in target and "prompt_rewrite" in target and flat_candidate is None:
            flat_candidate = (target, pos, end)
        elif ("storyboard" in target or "prompt_rewrite" in target) and other_candidate is None:
            other_candidate = (target, pos, end)
        # 已解码的完整非任务对象内部不可能另含任务键时跳过其子位置，避免 O(n²) 重复解析
        if not _has_task_keys(obj):
            while idx < len(positions) and positions[idx] < end:
                idx += 1

    chosen = flat_candidate or other_candidate
    if chosen is not None:
        obj, pos, end = chosen
        diag["had_prefix_text"] = bool(unfenced[:pos].strip())
        diag["candidate_mode"] = "raw_decode_flat_wrapped" if flat_candidate is not None else "raw_decode_partial"
        if flat_candidate is not None and "storyboard" not in obj:
            obj = dict(obj)
            obj["storyboard"] = {"episodes": obj.pop("episodes")}
            diag["wrapped_episodes"] = True
        return obj, diag

    # 前导说明文字后接 JSON 时也做截断识别：优先找 JSON 键开头的 `{ "`，无则回退首个 `[`
    m_start = re.search(r'\{\s*"', unfenced) or re.search(r"\[", unfenced)
    depth, in_str = _unclosed_json_state(unfenced[m_start.start():] if m_start else unfenced)
    suspected_truncation = bool(m_start) and (depth > 0 or in_str)
    diag["suspected_truncation"] = suspected_truncation
    diag["preview_head"] = raw[:160]
    diag["preview_tail"] = raw[-160:]
    if suspected_truncation:
        diag["error"] = "无法从 result.text 提取完整 JSON 对象（疑似输出超 max_tokens 被截断或 JSON 未闭合）"
    else:
        diag["error"] = "无法从 result.text 提取完整 JSON 对象"
    return None, diag


def parse_oh_stdout(stdout: str) -> Tuple[Optional[Dict[str, Any]], Optional[str], Dict[str, Any]]:
    lines = [ln for ln in str(stdout or "").splitlines() if ln.strip()]
    if not lines:
        return None, "stdout 为空", {}
    try:
        outer = json.loads(lines[-1], strict=False)
    except Exception:
        return None, "stdout 末行非合法 JSON", {}
    if not isinstance(outer, dict) or outer.get("type") != "result":
        return None, "stdout 末行不是 type=result 结果行", {}
    outer_text = str(outer.get("text") or "")
    task, diag = extract_task_json(outer_text)
    if task is None:
        # 附带原始 result.text 供 Sidecar 失败落盘留存（不直接写入 HTTP 响应）
        diag["result_text"] = outer_text
        return None, diag.get("error") or "提取任务 JSON 失败", diag
    return task, None, diag


def parse_duration_estimate_stdout(stdout: str) -> Tuple[Optional[Dict[str, Any]], Optional[str], Dict[str, Any]]:
    """解析时长评估子进程输出：末行 type=result 的 text 中提取含有效总秒数的 JSON 对象。"""
    lines = [ln for ln in str(stdout or "").splitlines() if ln.strip()]
    diag: Dict[str, Any] = {}
    if not lines:
        return None, "stdout 为空", diag
    try:
        outer = json.loads(lines[-1], strict=False)
    except Exception:
        return None, "stdout 末行非合法 JSON", diag
    if not isinstance(outer, dict) or outer.get("type") != "result":
        return None, "stdout 末行不是 type=result 结果行", diag
    raw_text = str(outer.get("text") or "")
    raw = raw_text.strip()
    diag = {"text_len": len(raw)}
    if not raw:
        diag["result_text"] = raw_text
        return None, "result.text 为空", diag

    candidates: List[Any] = []
    try:
        candidates.append(json.loads(raw, strict=False))
    except Exception:
        pass
    if "```" in raw:
        for bm in re.finditer(r"```(?:json|JSON)?\s*([\s\S]*?)```", raw):
            try:
                candidates.append(json.loads(bm.group(1).strip(), strict=False))
            except Exception:
                pass
    decoder = json.JSONDecoder(strict=False)
    for m in re.finditer(r'\{\s*"', raw):
        try:
            obj, _ = decoder.raw_decode(raw, m.start())
            if isinstance(obj, dict):
                candidates.append(obj)
        except Exception:
            continue

    def _num(value: Any) -> Optional[float]:
        if isinstance(value, bool):
            return None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        return num if num > 0 and num < 86400 else None

    for obj in candidates:
        if not isinstance(obj, dict):
            continue
        total = _num(obj.get("estimated_total_seconds", obj.get("estimated_seconds", obj.get("total_seconds"))))
        if total is None:
            continue
        total_i = int(round(total))
        low = _num(obj.get("low_seconds"))
        high = _num(obj.get("high_seconds"))
        low_i = int(round(low)) if low else max(1, int(total_i * 0.85))
        high_i = int(round(high)) if high else int(total_i * 1.15) + 1
        low_i = min(low_i, total_i)
        high_i = max(high_i, total_i)
        scenes = obj.get("scenes") if isinstance(obj.get("scenes"), list) else []
        ep_secs = obj.get("episode_seconds") if isinstance(obj.get("episode_seconds"), list) else []
        result = {
            "estimated_total_seconds": total_i,
            "low_seconds": low_i,
            "high_seconds": high_i,
            "rationale": str(obj.get("rationale") or obj.get("summary") or "")[:600],
            "scenes": scenes[:40],
            "episode_seconds": ep_secs[:50],
        }
        diag["candidate_mode"] = "duration_json"
        return result, None, diag

    diag["result_text"] = raw_text
    diag["preview_head"] = raw[:120]
    diag["preview_tail"] = raw[-120:]
    return None, "时长评估输出缺少有效的 estimated_total_seconds", diag
