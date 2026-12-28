# -*- coding: utf-8 -*-
"""OpenHarness 分镜与改写产物的确定性弱校验（openharness-upload-storyboard-rewrite 4.2）。

不调用原生 `_validate_episode_source_coverage` 强覆盖校验；只做确定性弱校验与语速软校验，
不做时长自动补足、镜头重排或确定性回退。函数不修改输入 result。
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from core.video_reference_gate import MAX_VIDEO_REFERENCE_IMAGES

REF_SECTIONS = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "overall_soundscape",
    "non_diegetic_music",
)
_PICTURE_RE = re.compile(r"<Picture\s+(\d+)>")
_ASSET_RE = re.compile(r"<Asset\s+\d+>", re.IGNORECASE)
_SPEECH_CHARS_PER_SECOND_SOFT = 5.0


def _num(value: Any) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def _compact(text: Any) -> str:
    return "".join(str(text or "").split())


_QUOTE_TRANS = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})
_TRAILING_PUNCT = "。！？!?；;，,、：:．. \t\r\n"


def _norm_quotes(text: Any) -> str:
    """弯引号归一为直引号（模型常把原文英文直引号自动排版成中文弯引号）。"""
    return str(text or "").translate(_QUOTE_TRANS)


def _compact_norm(text: Any) -> str:
    return _compact(_norm_quotes(text))


def _content_contains_note(content: str, source_text: str) -> Optional[str]:
    """返回 None 表示通过；返回字符串表示宽容命中的 soft note（None 之外的 None 值语义见调用处）。"""
    if source_text in content:
        return ""
    norm_ct = _compact_norm(content)
    norm_src = _compact_norm(source_text)
    if norm_src and norm_src in norm_ct:
        return "source_text 经去空白/弯直引号归一后包含于 content"
    core_src = norm_src.rstrip(_TRAILING_PUNCT)
    if len(core_src) >= 4 and core_src in norm_ct:
        return "source_text 末尾标点被续写替换（主体文字在 content 中原样保留）"
    return None


def expected_segment_picture_paths(artifacts: Dict[str, Any], segment: Dict[str, Any]) -> List[str]:
    """按与视频入参一致的顺序与上限计算该段参考图路径列表。

    规则：场景图在前、该段 characters 顺序的人物图在后、按选中路径去重；
    超过 MAX_VIDEO_REFERENCE_IMAGES(4) 时先移除场景图，再按顺序截断人物图。
    """
    from core.consumption import reference_assets_for_segment

    ordered: List[Tuple[str, str]] = []
    seen: Set[str] = set()
    for container, _key, asset in reference_assets_for_segment(artifacts, segment):
        path = str(asset.get("selected") or "").strip()
        if path and path not in seen:
            seen.add(path)
            ordered.append((container, path))
    if len(ordered) > MAX_VIDEO_REFERENCE_IMAGES:
        ordered = [item for item in ordered if item[0] != "settings"][:MAX_VIDEO_REFERENCE_IMAGES]
    return [p for _, p in ordered]


def validate_openharness_output(
    result: Any,
    *,
    original_text: str,
    artifacts: Optional[Dict[str, Any]] = None,
    asset_entries: Optional[List[Dict[str, Any]]] = None,
    allowed_location_names: Optional[Set[str]] = None,
    allowed_character_names: Optional[Set[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """返回 (违规清单, 语速软校验提示)。违规元素含 code / message 及可选 segment_id。"""
    violations: List[Dict[str, Any]] = []
    soft_notes: List[str] = []

    def add(code: str, message: str, seg_id: str = "") -> None:
        item: Dict[str, Any] = {"code": code, "message": message}
        if seg_id:
            item["segment_id"] = seg_id
        violations.append(item)

    if not isinstance(result, dict):
        add("structure", "顶层输出不是 JSON 对象")
        return violations, soft_notes
    sb = result.get("storyboard")
    pr = result.get("prompt_rewrite")
    cr = result.get("cleaning_report")
    sc = result.get("self_check")
    if not isinstance(sb, dict) or not isinstance(sb.get("episodes"), list):
        add("structure", "缺少 storyboard.episodes 数组")
    if not isinstance(pr, dict) or not isinstance(pr.get("items"), list):
        add("structure", "缺少 prompt_rewrite.items 数组")
    if not isinstance(cr, dict) or not isinstance(cr.get("ignored"), list):
        add("structure", "缺少 cleaning_report.ignored 数组")
    if not isinstance(sc, dict):
        add("structure", "缺少 self_check 对象")
    if violations:
        return violations, soft_notes

    ignored_texts: Set[str] = set()
    for idx, entry in enumerate(cr.get("ignored") or []):
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
            add("ignored_list", f"cleaning_report.ignored[{idx}] 缺少 text")
        elif not str(entry.get("reason") or "").strip():
            add("ignored_list", f"cleaning_report.ignored[{idx}] 缺少 reason")
        else:
            compact_ig = _compact_norm(entry["text"])
            if compact_ig:
                ignored_texts.add(compact_ig)

    segments_flat: List[Tuple[Dict[str, Any], str]] = []
    for ep_idx, ep in enumerate(sb.get("episodes") or []):
        if not isinstance(ep, dict):
            add("structure", f"episodes[{ep_idx}] 不是对象")
            continue
        ep_num = _num(ep.get("episode_number"))
        if ep_num is None or ep_num < 1:
            add("structure", f"episodes[{ep_idx}] 缺少有效 episode_number")
        segs = ep.get("segments")
        if not isinstance(segs, list):
            add("structure", f"episodes[{ep_idx}] 缺少 segments 数组")
            continue
        for seg in segs:
            if not isinstance(seg, dict):
                add("structure", f"episodes[{ep_idx}] 存在非对象片段")
                continue
            segments_flat.append((seg, str(seg.get("segment_id") or "").strip()))

    if not segments_flat:
        add("structure", "storyboard.episodes 没有任何片段")

    items = pr.get("items") or []
    seg_ids = [sid for _, sid in segments_flat]
    item_ids = [str(it.get("id") or "").strip() if isinstance(it, dict) else "" for it in items]
    if len(set(seg_ids)) != len(seg_ids) or any(not sid for sid in seg_ids):
        add("segment_id_unique", f"segment_id 存在空值或重复: {seg_ids[:10]}")
    if len(set(item_ids)) != len(item_ids) or any(not iid for iid in item_ids):
        add("item_id_unique", f"items[].id 存在空值或重复: {item_ids[:10]}")
    if len(items) != len(segments_flat) or set(item_ids) != set(seg_ids):
        add(
            "segment_item_mismatch",
            f"片段与提示词条目不对应：片段数 {len(segments_flat)} / 条目数 {len(items)}，"
            f"缺条目片段 {sorted(set(seg_ids) - set(item_ids))[:5]}，多余条目 {sorted(set(item_ids) - set(seg_ids))[:5]}",
        )

    item_by_id: Dict[str, Dict[str, Any]] = {}
    for it in items:
        if isinstance(it, dict):
            item_by_id.setdefault(str(it.get("id") or "").strip(), it)

    manifest_chars = {
        str(a.get("name") or "").strip()
        for a in (asset_entries or [])
        if isinstance(a, dict) and a.get("kind") == "character"
    }
    manifest_settings = {
        str(a.get("name") or "").strip()
        for a in (asset_entries or [])
        if isinstance(a, dict) and a.get("kind") == "setting"
    }
    allowed_locs = set(allowed_location_names or set()) | manifest_settings
    allowed_chars = set(allowed_character_names or set()) | manifest_chars

    compact_orig = _compact(original_text)
    norm_orig = _compact_norm(original_text)
    cursor = 0

    for seg, seg_id in segments_flat:
        location = str(seg.get("location") or "").strip()
        characters = seg.get("characters")
        if characters is None:
            characters = []
        if not isinstance(characters, list):
            add("structure", "片段 characters 字段不是数组", seg_id)
            characters = []
        if location and allowed_locs and location not in allowed_locs:
            add("asset_location", f"location「{location}」未命中素材清单或剧本场景名称", seg_id)
        for name in characters:
            nm = str(name or "").strip()
            if nm and allowed_chars and nm not in allowed_chars:
                add("asset_character", f"人物「{nm}」未命中素材清单人物名称", seg_id)

        shots = seg.get("shots")
        if not isinstance(shots, list) or not shots:
            add("structure", "片段缺少非空 shots 数组", seg_id)
            shots = []

        durations: List[float] = []
        for s_idx, shot in enumerate(shots, 1):
            if not isinstance(shot, dict):
                add("structure", f"第 {s_idx} 个镜头不是对象", seg_id)
                continue
            dur = _num(shot.get("duration"))
            if dur is None or dur < 2.0:
                add("shot_duration", f"镜头 {s_idx} 时长 {shot.get('duration')!r} 小于 2 秒或非数值", seg_id)
            else:
                durations.append(dur)
            source_text = str(shot.get("source_text") or "")
            content = str(shot.get("content") or "")
            if not source_text.strip():
                add("source_empty", f"镜头 {s_idx} source_text 为空", seg_id)
                continue
            ct_note = _content_contains_note(content, source_text)
            if ct_note is None:
                add("content_missing_source", f"镜头 {s_idx} content 未包含 source_text 主体（禁止改写原句）", seg_id)
            elif ct_note:
                soft_notes.append(f"{seg_id} 镜头{s_idx} content 宽容包含：{ct_note}")
            compact_src = _compact(source_text)
            norm_src = _compact_norm(source_text)
            for ig in ignored_texts:
                if norm_src == ig or (len(ig) >= 6 and ig in norm_src):
                    add("ignored_as_source", f"镜头 {s_idx} source_text 属于忽略清单文本", seg_id)
                    break
            pos = norm_orig.find(norm_src, cursor)
            if pos < 0:
                first_pos = norm_orig.find(norm_src)
                if first_pos >= 0 and first_pos < cursor:
                    add("source_order", f"镜头 {s_idx} source_text 在原文中的位置早于前序镜头（时序回退）", seg_id)
                else:
                    add("source_not_found", f"镜头 {s_idx} source_text 无法在 meta.original_text 定位: {source_text[:40]!r}", seg_id)
            else:
                cursor = pos
                if compact_src and compact_src not in compact_orig:
                    soft_notes.append(f"{seg_id} 镜头{s_idx} source_text 经弯直引号归一后在原文定位（仅引号排版差异）")

        total_shot = sum(durations)
        if not (5.0 <= total_shot <= 15.0):
            add("segment_duration", f"片段镜头时长之和 {total_shot:g} 秒不在 5–15 秒范围", seg_id)
        td = _num(seg.get("total_duration"))
        if td is not None and abs(td - total_shot) > 1e-6:
            add("duration_sum_mismatch", f"total_duration({td:g}) 与镜头时长之和({total_shot:g})不一致", seg_id)

        # 语速软校验（不判失败）：统计台词字数 / 片段时长
        dialogue_chars = 0
        for shot in shots:
            if isinstance(shot, dict):
                st = str(shot.get("source_text") or "")
                for line in st.splitlines():
                    ls = line.strip()
                    if "：" in ls and not ls.startswith(("△", "【", "#", "|")):
                        body = re.sub(r"（.*?）", "", ls.split("：", 1)[1])
                        dialogue_chars += len(_compact(body))
        if total_shot > 0 and dialogue_chars / total_shot > _SPEECH_CHARS_PER_SECOND_SOFT:
            soft_notes.append(
                f"{seg_id}: 估算台词 {dialogue_chars} 字 / {total_shot:g}s "
                f"≈ {dialogue_chars / total_shot:.1f} 字/秒，语速偏快"
            )

        item = item_by_id.get(seg_id)
        if not item:
            continue
        rp = item.get("rewritten_prompt")
        if not isinstance(rp, str) or not rp.strip():
            add("prompt_empty", "rewritten_prompt 为空或非字符串", seg_id)
        else:
            if item.get("input_mode") != "Ref2VA":
                add("input_mode", f"input_mode={item.get('input_mode')!r} 不是 Ref2VA", seg_id)
            positions: List[Tuple[str, int, int]] = []
            for sec in REF_SECTIONS:
                m = re.search(rf"(?im)^\s*{sec}\s*:\s*", rp)
                if not m:
                    m = re.search(rf"{sec}\s*:\s*", rp, re.IGNORECASE)
                if not m:
                    add("prompt_section_missing", f"提示词缺少六段字段: {sec}", seg_id)
                    continue
                positions.append((sec, m.start(), m.end()))
            if len(positions) == len(REF_SECTIONS):
                for i in range(1, len(positions)):
                    if positions[i][1] < positions[i - 1][1]:
                        add("prompt_sections_order", f"提示词字段 {positions[i][0]} 顺序不正确", seg_id)
                        break
                for i, (sec, _start, end) in enumerate(positions):
                    next_start = positions[i + 1][1] if i + 1 < len(positions) else len(rp)
                    if not rp[end:next_start].strip():
                        add("prompt_section_missing", f"提示词六段字段内容为空: {sec}", seg_id)
            if _ASSET_RE.search(rp):
                add("asset_label_leak", "提示词中残留输入侧 <Asset N> 标签", seg_id)
            if artifacts is not None:
                expected_count = len(expected_segment_picture_paths(artifacts, seg))
                used_pics = [int(n) for n in _PICTURE_RE.findall(rp)]
                expected_set = set(range(1, expected_count + 1))
                if set(used_pics) != expected_set or max(used_pics, default=0) > MAX_VIDEO_REFERENCE_IMAGES:
                    add(
                        "picture_labels",
                        f"<Picture N> 引用 {sorted(set(used_pics))} 与该段实际参考图 1..{expected_count}（上限 {MAX_VIDEO_REFERENCE_IMAGES}）不一致",
                        seg_id,
                    )

    return violations, soft_notes


def summarize_noncompliant_segments(
    result: Dict[str, Any], violations: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """提取仅不合规片段的 JSON 摘要与对应提示词，供整任务修正重试（不附整份输出）。"""
    bad_ids = sorted({str(v["segment_id"]) for v in violations if v.get("segment_id")})
    sb = result.get("storyboard") if isinstance(result.get("storyboard"), dict) else {}
    pr = result.get("prompt_rewrite") if isinstance(result.get("prompt_rewrite"), dict) else {}
    items_by_id = {
        str(it.get("id") or "").strip(): it for it in (pr.get("items") or []) if isinstance(it, dict)
    }
    segs: List[Dict[str, Any]] = []
    prompts: List[Dict[str, Any]] = []
    for ep in sb.get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        for seg in ep.get("segments") or []:
            if isinstance(seg, dict) and str(seg.get("segment_id") or "").strip() in bad_ids:
                segs.append(seg)
                sid = str(seg.get("segment_id") or "").strip()
                if sid in items_by_id:
                    prompts.append({
                        "id": sid,
                        "rewritten_prompt": str(items_by_id[sid].get("rewritten_prompt") or "")[:1500],
                    })
    return {"bad_segment_ids": bad_ids, "segments": segs, "items": prompts}


__all__ = [
    "REF_SECTIONS",
    "expected_segment_picture_paths",
    "summarize_noncompliant_segments",
    "validate_openharness_output",
]
