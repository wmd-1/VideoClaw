# -*- coding: utf-8 -*-
"""剧本时长估算与判定（openspec: storyboard-duration-alignment）。

纯确定性路径：不调用模型，供导入/生成结束时写入 `meta.duration_estimate` 与
`meta.duration_check`，以及手改正文后即时刷新。模型给出的逐行建议已由导入管线
合并进 `line_annotations`，这里统一按同步计时规则复算。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

_NON_SPEECH_LABELS = {
    "画面", "ai提示词", "ai 提示词", "提示词", "配乐／音效", "配乐/音效", "配乐", "音效",
    "字幕", "过渡", "制作提示", "制作说明", "镜头", "整体风格", "风格", "声音设计",
}
_SPOKEN_LINE_RE = re.compile(r"^\s*([^:：\n]{1,24}?)(?:[（(][^）)\n]{0,40}[）)])?[:：]\s*(.+)$")

from core import duration_target


def _annotate_episode(artifact: Dict[str, Any], episode: Dict[str, Any]) -> List[dict]:
    from core.agents.storyboard_agent import StoryboardAgent

    meta = artifact.get("meta") if isinstance(artifact.get("meta"), dict) else {}
    baseline = str(meta.get("original_text") or "")
    _, units = StoryboardAgent._annotate_episode_script(
        str(episode.get("content") or ""),
        [item for item in (artifact.get("characters") or []) if isinstance(item, dict)],
        [item for item in (artifact.get("settings") or []) if isinstance(item, dict)],
        annotations=artifact.get("line_annotations"),
        scene_spans=artifact.get("scene_spans"),
        line_offset=episode.get("line_start"),
        baseline_line_count=len(baseline.split("\n")) if baseline else None,
    )
    return units


def estimate_artifact(
    artifact: Dict[str, Any],
    *,
    target_seconds: Optional[int] = None,
    targets_by_episode: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """按当前正文估算总时长与最低可达；返回可写入 meta 的结构。

    ``target_seconds`` 是每集目标，比较按集进行（多集不得用总时长对每集目标）；
    ``targets_by_episode`` 可提供按集目标覆盖（如剧本每集标题下的片长标注）。
    """
    if not isinstance(artifact, dict):
        return {"total": 0, "low": 0, "high": 0, "minimum": 0, "status": "unknown", "per_episode": []}
    episodes = [ep for ep in (artifact.get("episodes") or []) if isinstance(ep, dict)]
    overrides = targets_by_episode if isinstance(targets_by_episode, dict) else {}
    per_episode: List[dict] = []
    total = 0
    minimum = 0
    for episode in episodes:
        units = _annotate_episode(artifact, episode)
        episode_total = sum(int(unit.get("duration") or 0) for unit in units)
        scene_count = len({unit.get("scene_key") for unit in units}) or 1
        # 最低可达不可能高于当前估算（切分后的逐片舍入会略抬高 floor）。
        episode_minimum = min(
            duration_target.minimum_reachable(units, scene_count), episode_total
        )
        ep_number = episode.get("episode_number")
        episode_target = target_seconds
        override = overrides.get(str(ep_number)) if ep_number is not None else None
        if override is not None:
            episode_target = override
        total += episode_total
        minimum += episode_minimum
        per_episode.append({
            "episode_number": ep_number,
            "total": episode_total,
            "minimum": episode_minimum,
            "lines": len(units),
            "target_seconds": episode_target,
            "status": duration_target.classify_duration(episode_total, episode_target),
        })
    statuses = [item["status"] for item in per_episode if item["status"] != "unknown"]
    if "over" in statuses:
        status = "over"
    elif "under" in statuses:
        status = "under"
    elif statuses:
        status = "ok"
    else:
        status = "unknown"
    return {
        "total": total,
        "low": int(total * 0.85),
        "high": int(total * 1.15),
        "minimum": minimum,
        "status": status,
        "per_episode": per_episode,
        "confidence": "rule",
    }


def _target_overrides(meta: Dict[str, Any]) -> Dict[str, int]:
    """每集目标覆盖：用户填写优先于剧本按集标注。"""
    if str(meta.get("target_duration_source") or "") == duration_target.SOURCE_USER:
        return {}
    overrides: Dict[str, int] = {}
    by_episode = meta.get("target_duration_by_episode")
    if isinstance(by_episode, dict):
        for key, entry in by_episode.items():
            seconds = entry.get("seconds") if isinstance(entry, dict) else entry
            clamped = duration_target.clamp_target_seconds(seconds)
            if clamped is not None:
                overrides[str(key)] = clamped
    return overrides


def _is_openharness_import(artifact: Any) -> bool:
    if not isinstance(artifact, dict):
        return False
    meta = artifact.get("meta") if isinstance(artifact.get("meta"), dict) else {}
    summary = meta.get("import_summary") if isinstance(meta.get("import_summary"), dict) else {}
    return str(summary.get("mode") or "") == "openharness"


def _spoken_seconds_for_content(content: str) -> Tuple[int, int]:
    """仅按说话台词字数估算语速秒数（不把画面描述/AI提示词/配乐说明重复计入）。"""
    total = 0
    spoken_lines = 0
    for raw in str(content or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("【") or line.startswith("#"):
            continue
        m = _SPOKEN_LINE_RE.match(line)
        if not m:
            continue
        speaker = m.group(1).strip()
        if speaker in _NON_SPEECH_LABELS or speaker.lower() in _NON_SPEECH_LABELS:
            continue
        spoken = m.group(2)
        n_chars = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", spoken))
        if n_chars <= 0:
            continue
        total += max(2, int(round(n_chars / 4.5)))
        spoken_lines += 1
    return total, spoken_lines


def dialogue_fallback_total(artifact: Dict[str, Any]) -> int:
    """供 oh 导入计算无 OH 结果时的粗略参考目标秒数。"""
    total = 0
    for ep in artifact.get("episodes") or []:
        if isinstance(ep, dict):
            total += _spoken_seconds_for_content(str(ep.get("content") or ""))[0]
    return total


def _write_duration_check(meta: Dict[str, Any], estimate: Dict[str, Any], target: Optional[int]) -> None:
    per_episode = [
        {
            "episode_number": item.get("episode_number"),
            "target_seconds": item.get("target_seconds"),
            "estimate_seconds": item.get("total", 0),
            "minimum_seconds": item.get("minimum", 0),
            "lines": item.get("lines", 0),
            "status": item.get("status"),
        }
        for item in (estimate.get("per_episode") or [])
    ]
    meta["duration_check"] = {
        "status": estimate["status"],
        "target_seconds": target,
        "target_source": str(meta.get("target_duration_source") or ""),
        "estimate_seconds": estimate["total"],
        "minimum_seconds": estimate["minimum"],
        "episode_count": len(per_episode),
        "per_episode": per_episode,
        "timecode_seconds": meta.get("target_duration_global_seconds"),
    }


def _aggregate_status(per_ep: List[Dict[str, Any]]) -> str:
    statuses = [item["status"] for item in per_ep if item.get("status") and item.get("status") != "unknown"]
    if "over" in statuses:
        return "over"
    if "under" in statuses:
        return "under"
    if statuses:
        return "ok"
    return "unknown"


def apply_oh_duration_estimate(artifact: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    """把 OpenHarness 全本时长评估结果写入 meta.duration_estimate / duration_check。

    多集语义与原生一致：meta.target_duration_seconds 是每集基础目标（可为 None），
    逐集应用 target_duration_by_episode 覆盖后比较；顶层 status 由 per_episode 汇总。
    """
    meta = artifact.setdefault("meta", {})
    raw_total = max(1, int(result.get("estimated_total_seconds") or 1))
    episodes = [ep for ep in (artifact.get("episodes") or []) if isinstance(ep, dict)]
    ep_map: Dict[int, int] = {}
    for item in (result.get("episode_seconds") or []):
        if isinstance(item, dict) and item.get("episode_number") is not None:
            try:
                val = int(item.get("seconds") or 0)
            except (TypeError, ValueError):
                continue
            if val > 0:
                ep_map[int(item["episode_number"])] = val
    weights = [max(1, len(str(ep.get("content") or ""))) for ep in episodes]
    weight_sum = sum(weights) or 1
    ep_totals: List[int] = []
    if len(episodes) == 1:
        ep_totals = [raw_total]
    else:
        for idx, ep in enumerate(episodes):
            ep_no = ep.get("episode_number")
            try:
                key_no = int(ep_no)
            except (TypeError, ValueError):
                key_no = -1
            fallback_ep = max(1, int(round(raw_total * weights[idx] / weight_sum)))
            ep_totals.append(ep_map.get(key_no) or fallback_ep)
    total = sum(ep_totals) if ep_totals else raw_total
    ratio = (total / raw_total) if raw_total else 1.0
    low = max(1, min(int(round(int(result.get("low_seconds") or raw_total) * ratio)), total))
    high = max(total, int(round(int(result.get("high_seconds") or raw_total) * ratio)))

    base_target = duration_target.clamp_target_seconds(meta.get("target_duration_seconds"))
    overrides = _target_overrides(meta)
    per_ep: List[Dict[str, Any]] = []
    for idx, ep in enumerate(episodes):
        ep_no = ep.get("episode_number")
        ep_total = ep_totals[idx]
        explicit_target = overrides.get(str(ep_no), base_target)
        compare_target = explicit_target if explicit_target is not None else ep_total
        per_ep.append({
            "episode_number": ep_no,
            "total": ep_total,
            "minimum": max(1, int(round(low * ep_total / total))),
            "lines": 0,
            "target_seconds": explicit_target,
            "status": duration_target.classify_duration(ep_total, compare_target),
        })
    estimate = {
        "total": total,
        "low": low,
        "high": high,
        "minimum": low,
        "status": _aggregate_status(per_ep),
        "per_episode": per_ep,
        "confidence": "openharness_llm",
        "method": "openharness",
        "rationale": str(result.get("rationale") or "")[:600],
        "scenes": result.get("scenes") if isinstance(result.get("scenes"), list) else [],
    }
    meta["duration_estimate"] = estimate
    _write_duration_check(meta, estimate, base_target)
    return estimate


def _refresh_oh_fallback(artifact: Dict[str, Any]) -> Dict[str, Any]:
    """oh 模式手动编辑或无 OH 结果时的兜底：仅按台词字数，逐集比较各自目标，不把总和写入每集目标。"""
    meta = artifact.setdefault("meta", {})
    episodes = [ep for ep in (artifact.get("episodes") or []) if isinstance(ep, dict)]
    base_target = duration_target.clamp_target_seconds(meta.get("target_duration_seconds"))
    overrides = _target_overrides(meta)
    per_ep: List[Dict[str, Any]] = []
    total = 0
    for ep in episodes:
        sec, n_lines = _spoken_seconds_for_content(str(ep.get("content") or ""))
        total += sec
        ep_no = ep.get("episode_number")
        explicit_target = overrides.get(str(ep_no), base_target)
        compare_target = explicit_target if explicit_target is not None else sec
        per_ep.append({
            "episode_number": ep.get("episode_number"),
            "total": sec,
            "minimum": max(1, int(round(sec * 0.85))),
            "lines": n_lines,
            "target_seconds": explicit_target,
            "status": duration_target.classify_duration(sec, compare_target),
        })
    estimate = {
        "total": total,
        "low": int(total * 0.85),
        "high": int(total * 1.2),
        "minimum": int(total * 0.85),
        "status": _aggregate_status(per_ep),
        "per_episode": per_ep,
        "confidence": "rule_fallback",
        "method": "dialogue_fallback",
    }
    meta["duration_estimate"] = estimate
    _write_duration_check(meta, estimate, base_target)
    return estimate


def refresh_artifact(artifact: Dict[str, Any]) -> Dict[str, Any]:
    """把手改后的估算与判定写回剧本 meta；返回写入的结构。"""
    if not isinstance(artifact, dict):
        return {}
    if _is_openharness_import(artifact):
        return _refresh_oh_fallback(artifact)
    meta = artifact.setdefault("meta", {})
    target = duration_target.clamp_target_seconds(meta.get("target_duration_seconds"))
    estimate = estimate_artifact(
        artifact,
        target_seconds=target,
        targets_by_episode=_target_overrides(meta),
    )
    meta["duration_estimate"] = estimate
    _write_duration_check(meta, estimate, target)
    return estimate
