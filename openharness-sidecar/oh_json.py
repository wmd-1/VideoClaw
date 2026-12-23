# -*- coding: utf-8 -*-
"""解析 `oh -p --output-format json` 的 stdout（与后端 openharness_client 配合的单行 JSON 契约）。"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple


def extract_task_json(text: str) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    raw = str(text or "").strip()
    diag: Dict[str, Any] = {"text_len": len(raw), "fenced": False, "had_prefix_text": False, "candidate_mode": ""}
    if not raw:
        diag["error"] = "result.text 为空"
        return None, diag

    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            diag["candidate_mode"] = "direct"
            return obj, diag
    except Exception:
        pass

    unfenced = raw
    if "```" in raw:
        matches = list(re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL))
        if matches:
            try:
                obj = json.loads(matches[-1].group(1))
                if isinstance(obj, dict):
                    diag["fenced"] = True
                    diag["had_prefix_text"] = bool(raw[: matches[-1].start()].strip())
                    diag["candidate_mode"] = "fence_block"
                    return obj, diag
            except Exception:
                pass
        unfenced = raw.replace("```json", "").replace("```JSON", "").replace("```", "").strip()
        try:
            obj = json.loads(unfenced)
            if isinstance(obj, dict):
                diag["fenced"] = True
                diag["candidate_mode"] = "unfence_direct"
                return obj, diag
        except Exception:
            pass

    decoder = json.JSONDecoder()
    positions: List[int] = [m.start() for m in re.finditer(r'\{\s*"', unfenced)]
    flat_candidate = None
    other_candidate = None
    for pos in reversed(positions):
        try:
            obj, end = decoder.raw_decode(unfenced, pos)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if "storyboard" in obj and "prompt_rewrite" in obj:
            prefix = unfenced[:pos].strip()
            diag["had_prefix_text"] = bool(prefix)
            diag["candidate_mode"] = "raw_decode_task"
            diag["trailing_after_json"] = unfenced[pos + end :].strip()[:120]
            return obj, diag
        if "episodes" in obj and "prompt_rewrite" in obj and flat_candidate is None:
            flat_candidate = (obj, pos, end)
        elif ("storyboard" in obj or "prompt_rewrite" in obj) and other_candidate is None:
            other_candidate = (obj, pos, end)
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

    diag["error"] = "无法从 result.text 提取完整 JSON 对象"
    return None, diag


def parse_oh_stdout(stdout: str) -> Tuple[Optional[Dict[str, Any]], Optional[str], Dict[str, Any]]:
    lines = [ln for ln in str(stdout or "").splitlines() if ln.strip()]
    if not lines:
        return None, "stdout 为空", {}
    try:
        outer = json.loads(lines[-1])
    except Exception:
        return None, "stdout 末行非合法 JSON", {}
    if not isinstance(outer, dict) or outer.get("type") != "result":
        return None, "stdout 末行不是 type=result 结果行", {}
    task, diag = extract_task_json(str(outer.get("text") or ""))
    if task is None:
        return None, diag.get("error") or "提取任务 JSON 失败", diag
    return task, None, diag
