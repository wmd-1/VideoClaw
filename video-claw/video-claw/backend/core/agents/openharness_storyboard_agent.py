# -*- coding: utf-8 -*-
"""OpenHarness 模式 STORYBOARD 阶段执行器（openharness-upload-storyboard-rewrite 4.3 / 4.4）。

- 剧本取 `meta.original_text`（与弱校验定位基准同源），不取清洗后正文；
- 素材清单只含角色阶段已选中图片，按「场景在前、人物在后」编 `<Asset N>`；
- 后端进程内按会话复用 `PromptRewriteAgent` 的 VLM grounding 提示词与 `grounding_cache`；
- 单次 `oh -p` 全量输出 → 弱校验 → 最多 2 次整任务修正重试（只附违规清单与不合规片段摘要）；
- 通过后回填后端字段与同源指纹条目，经 `extra_artifacts` 由引擎同事务合并 `prompt_rewrite`。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from config import Config
from core import h3_modes
from core.agents.base_agent import AgentInterface
from core.agents.prompt_rewrite_agent import PromptRewriteAgent
from core.grounding_cache import content_sha256
from core.h3_modes import resolve_grounding_model, resolve_style_key
from core.openharness_client import OpenHarnessClient, OpenHarnessError
from core.openharness_validator import (
    summarize_noncompliant_segments,
    validate_openharness_output,
)

logger = logging.getLogger(__name__)

MAX_CORRECTION_RETRIES = 2


def _picture_prefix_strip(text: str) -> str:
    return re.sub(r"^<Picture\s+\d+>\s*[:：]\s*", "", str(text or "").strip()).strip()


class OpenHarnessStoryboardAgent(AgentInterface):
    def __init__(self, client: Optional[OpenHarnessClient] = None):
        super().__init__(name="OpenHarnessStoryboard")
        self._client: Optional[OpenHarnessClient] = client

    def _get_client(self) -> OpenHarnessClient:
        if self._client is None:
            self._client = OpenHarnessClient(
                Config.OPENHARNESS_BASE_URL,
                timeout=float(Config.OPENHARNESS_TIMEOUT),
                max_concurrency=int(Config.OPENHARNESS_MAX_CONCURRENCY),
            )
        return self._client

    async def _build_asset_manifest(
        self,
        input_data: Dict[str, Any],
        script_artifact: Dict[str, Any],
        char_artifact: Dict[str, Any],
        pr_agent: PromptRewriteAgent,
        grounding_model: str,
        sid: str,
    ) -> Tuple[str, List[Dict[str, Any]], Set[str]]:
        """组装素材清单文本、选中素材条目、剧本场景名集合。"""
        entries: List[Dict[str, Any]] = []
        manifest_lines: List[str] = []

        ordered_assets: List[Tuple[str, Dict[str, Any]]] = []
        for asset in char_artifact.get("settings") or []:
            if isinstance(asset, dict):
                ordered_assets.append(("setting", asset))
        for asset in char_artifact.get("characters") or []:
            if isinstance(asset, dict):
                ordered_assets.append(("character", asset))

        for kind, asset in ordered_assets:
            # 未选中图片的人物/场景不进入素材清单
            path = str(asset.get("selected") or "").strip()
            if not path:
                continue
            name = str(asset.get("name") or asset.get("id") or "").strip()
            if not name:
                continue
            kind_label = "场景" if kind == "setting" else "人物"
            desc = str(asset.get("description") or "").strip()
            h3_desc = str(asset.get("h3_description") or "").strip()
            voice = str(asset.get("voice_description") or "").strip()

            visual_desc = ""
            image_hash = ""
            try:
                # 与 PromptRewriteAgent 同一 grounding 提示词、policy_version 与会话级 grounding_cache
                raw_desc, hashes = await asyncio.to_thread(
                    pr_agent._grounding_describe, [path], grounding_model, sid
                )
                visual_desc = _picture_prefix_strip(raw_desc)
                if hashes:
                    image_hash = hashes[0]
            except Exception as exc:  # noqa: BLE001 - grounding 失败回退文本设定，不阻塞
                logger.warning("[OpenHarnessStoryboard] 素材 grounding 失败回退设定说明: %s", type(exc).__name__)

            entry: Dict[str, Any] = {
                "index": len(entries) + 1,
                "asset_label": f"<Asset {len(entries) + 1}>",
                "kind": kind,
                "name": name,
                "selected": path,
                "image_hash": image_hash or (
                    content_sha256(os.path.abspath(path)) if os.path.exists(path) else ""
                ),
            }
            entries.append(entry)

            parts = [f"设定：{desc}" if desc else "设定：（未填写）"]
            if visual_desc:
                parts.append(f"参考图实际画面：{visual_desc}")
            elif desc:
                parts.append("参考图实际画面：（视觉描述暂缺，以设定说明为准）")
            else:
                parts.append("参考图实际画面：（暂无视觉描述）")
            if h3_desc:
                parts.append(f"统一外观规范（h3_description）：{h3_desc}")
            if voice:
                parts.append(f"统一音色（voice_description）：{voice}")
            manifest_lines.append(f"{entry['asset_label']}：{kind_label}·{name}——" + "；".join(parts))

        if not manifest_lines:
            manifest_lines.append("（角色阶段暂无已选中参考图）")

        script_location_names: Set[str] = set()
        for s in script_artifact.get("settings") or []:
            if isinstance(s, dict) and str(s.get("name") or "").strip():
                script_location_names.add(str(s.get("name")).strip())

        return "\n".join(manifest_lines), entries, script_location_names

    @staticmethod
    def _format_retry_section(violations: List[Dict[str, Any]], result: Dict[str, Any]) -> str:
        summary = summarize_noncompliant_segments(result, violations)
        viol_text = json.dumps(violations[:60], ensure_ascii=False)
        summary_text = json.dumps(summary, ensure_ascii=False)
        return (
            "上次完整输出未通过弱校验。请修正全部问题后重新一次性输出完整 JSON（不要只输出修正片段）。\n"
            f"违规清单：{viol_text}\n不合规片段摘要：{summary_text}"
        )

    def _backfill_artifacts(
        self,
        task: Dict[str, Any],
        input_data: Dict[str, Any],
        script_artifact: Dict[str, Any],
        pr_agent: PromptRewriteAgent,
        soft_notes: List[str],
        client_meta: Dict[str, Any],
        sid: str,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        artifacts = self._session_artifacts(input_data)
        session_meta = self._session_meta(input_data)

        raw_items_by_id = {
            str(it.get("id") or "").strip(): it for it in (task.get("prompt_rewrite", {}).get("items") or [])
            if isinstance(it, dict)
        }
        self_check = dict(task.get("self_check") or {})
        notes = self_check.get("notes")
        base_notes = notes if isinstance(notes, str) else (json.dumps(notes, ensure_ascii=False) if notes else "")
        if soft_notes:
            self_check["notes"] = (base_notes + "；" if base_notes else "") + "；".join(soft_notes)
        self_check.setdefault("pace_soft_warnings", list(soft_notes))
        if soft_notes:
            self_check["dialogue_pace_ok"] = False

        norm_episodes: List[Dict[str, Any]] = []
        prompt_by_new_id: Dict[str, str] = {}
        used_ids: Set[str] = set()
        for ep_idx, ep in enumerate(task["storyboard"]["episodes"], 1):
            raw_ep_n = ep.get("episode_number")
            try:
                ep_n = int(raw_ep_n)
            except (TypeError, ValueError):
                ep_n = ep_idx
            norm_segs: List[Dict[str, Any]] = []
            for seq, seg in enumerate(ep.get("segments") or [], 1):
                raw_id = str(seg.get("segment_id") or "").strip()
                orig_item = raw_items_by_id[raw_id]
                base_n = seq
                new_id = f"seg_{ep_n:02d}_{seq:02d}"
                bump = 1
                while new_id in used_ids:
                    bump += 1
                    new_id = f"seg_{ep_n:02d}_{base_n}_{bump}"
                used_ids.add(new_id)
                prompt_by_new_id[new_id] = str(orig_item.get("rewritten_prompt") or "").strip()

                shots_out: List[Dict[str, Any]] = []
                durations_sum: float = 0.0
                for sh_idx, sh in enumerate(seg.get("shots") or [], 1):
                    raw_d = sh.get("duration")
                    f_d = float(raw_d)
                    d_val: Any = int(f_d) if f_d.is_integer() else round(f_d, 2)
                    durations_sum += float(d_val)
                    st = sh.get("source_text") if isinstance(sh.get("source_text"), str) else ""
                    shot_out: Dict[str, Any] = {
                        "shot_number": sh_idx,
                        "shot_type": str(sh.get("shot_type") or "中景").strip() or "中景",
                        "duration": d_val,
                        "unit_id": str(sh.get("unit_id") or f"u_{ep_n:03d}_{sh_idx:03d}"),
                        "source_unit_id": str(sh.get("source_unit_id") or sh.get("unit_id") or f"u_{ep_n:03d}_{sh_idx:03d}"),
                        "part_index": int(sh.get("part_index") or 1),
                        "part_count": int(sh.get("part_count") or 1),
                        "source_text": st,
                        "content": str(sh.get("content") or st),
                    }
                    shots_out.append(shot_out)
                total_duration: Any = (
                    int(durations_sum) if float(durations_sum).is_integer() else round(durations_sum, 2)
                )
                seg_out: Dict[str, Any] = {
                    "segment_id": new_id,
                    "segment_number": seq,
                    "total_duration": total_duration,
                    "location": str(seg.get("location") or "").strip(),
                    "characters": [str(c).strip() for c in (seg.get("characters") or []) if str(c).strip()],
                    "shots": shots_out,
                    "episode_number": ep_n,
                }
                for opt_key in ("scene_time", "scene_space", "scene_context"):
                    val = str(seg.get(opt_key) or "").strip()
                    if val:
                        seg_out[opt_key] = val
                norm_segs.append(seg_out)

            script_eps = script_artifact.get("episodes") or []
            default_title = ""
            if 0 <= ep_idx - 1 < len(script_eps) and isinstance(script_eps[ep_idx - 1], dict):
                default_title = str(script_eps[ep_idx - 1].get("act_title") or "")
            norm_episodes.append({
                "episode_number": ep_n,
                "episode_title": str(ep.get("episode_title") or default_title or f"第{ep_n}集"),
                "segments": norm_segs,
            })

        storyboard_payload: Dict[str, Any] = {
            "session_id": sid,
            "episodes": norm_episodes,
            "created_at": datetime.now().isoformat(),
            "meta": {
                "source": "openharness",
                "cleaning_report": task.get("cleaning_report") or {},
                "self_check": self_check,
                "model": str(client_meta.get("model") or ""),
                "skill_version": str(client_meta.get("skill_version") or ""),
                "elapsed_ms": client_meta.get("elapsed_ms"),
            },
        }

        # 与 PromptRewriteAgent.process 完全同源的参数与函数计算条目、grounding 与指纹
        video_generation_mode = str(
            input_data.get("video_generation_mode")
            or session_meta.get("video_generation_mode")
            or "reference"
        )
        video_model, contract = pr_agent._duration_model(input_data, session_meta, video_generation_mode)
        session_override = input_data.get("video_duration") or session_meta.get("video_duration")
        h3_segments = pr_agent._collect_segments(
            storyboard_payload,
            model=video_model,
            session_override=session_override,
            contract=contract,
        )
        scene_map = {
            s.get("id"): s for s in (artifacts.get("reference_generation", {}).get("scenes", []) or [])
            if isinstance(s, dict) and s.get("id")
        }
        grounding_model = resolve_grounding_model(input_data, session_meta)
        artifacts_for_fp = {**artifacts, "storyboard": storyboard_payload}
        style_key = resolve_style_key(input_data, session_meta)

        items_out: List[Dict[str, Any]] = []
        for seg in h3_segments:
            seg_id = seg["id"]
            # current_fingerprint 是模式与指纹唯一入口，内部参数与 _input_fingerprint_parts 同源
            mode, fingerprint, dimensions = h3_modes.current_fingerprint(
                seg_id,
                video_generation_mode,
                h3_segments,
                scene_map,
                artifacts_for_fp,
                style=style_key,
                grounding_model=grounding_model,
            )
            reference_images = pr_agent._grounding_images(seg, h3_segments, scene_map, mode, artifacts=artifacts_for_fp)
            try:
                g_desc, g_hashes = pr_agent._grounding_describe(reference_images, grounding_model, sid)
            except Exception:  # noqa: BLE001 - grounding 降级不阻塞
                g_desc, g_hashes = "", []
            if g_desc or g_hashes:
                grounding_meta: Optional[Dict[str, Any]] = {
                    "image_hash": g_hashes[0] if g_hashes else "",
                    "image_hashes": list(g_hashes),
                    "model": grounding_model,
                    "described": bool(g_desc),
                }
            elif mode in ("I2VA", "FL2VA", "Ref2VA"):
                grounding_meta = {"described": False, "text_only": True, "model": grounding_model}
            else:
                grounding_meta = None

            item = PromptRewriteAgent._make_item(
                seg,
                prompt_by_new_id.get(seg_id, ""),
                mode,
                grounding_meta=grounding_meta,
                prev_item=None,
                fingerprint=fingerprint,
                dimensions=dimensions,
            )
            items_out.append(item)

        return storyboard_payload, {"items": items_out}

    async def process(self, input_data: Any, intervention: Optional[Dict] = None) -> Dict:
        input_data = self._merge_session_params(input_data if isinstance(input_data, dict) else {})
        sid = str(input_data.get("session_id") or self._session_meta(input_data).get("session_id") or "")
        if not sid:
            raise ValueError("OpenHarnessStoryboard 缺少 session_id")

        # 手动编辑分镜：走既有人工介入路径，不调用智能体；返回原生形状且不携带 extra_artifacts，
        # 使引擎同步钩子按既有机制把受影响提示词条目置为待重新生成。
        if intervention and "modified_storyboard" in intervention:
            modified_episodes = intervention["modified_storyboard"]
            if isinstance(modified_episodes, str):
                modified_episodes = json.loads(modified_episodes)
            return {
                "payload": {
                    "session_id": sid,
                    "episodes": modified_episodes,
                    "user_modified": True,
                    "updated_at": datetime.now().isoformat(),
                },
                "stage_completed": True,
            }

        self._check_cancel()
        script_artifact = self._session_artifact(input_data, "script_generation")
        original_text = str((script_artifact.get("meta") or {}).get("original_text") or "")
        if not original_text.strip():
            raise ValueError("OpenHarness 分镜缺少剧本产物 meta.original_text 原始剧本文本")

        limit = int(Config.OPENHARNESS_MAX_SCRIPT_CHARS or 0)
        if limit > 0 and len(original_text) > limit:
            raise ValueError(
                f"原始剧本长度超过 openharness.max_script_chars 上限（当前 {len(original_text)} 字 > 上限 {limit} 字）。"
                f"单次全量分镜与提示词改写在超长文本下会触发模型输出截断，"
                f"请将剧本精简至 {limit} 字以内，或拆分为多个独立项目/会话分别上传（各项目独立成片，不会自动合并）；"
                f"也可由管理员调整 openharness.max_script_chars 配置（0 表示不限制）。"
            )

        self._report_progress("智能分镜改写", "正在组装剧本与素材视觉描述...", 5)
        pr_agent = PromptRewriteAgent()
        grounding_model = resolve_grounding_model(input_data, self._session_meta(input_data))
        char_artifact = self._session_artifact(input_data, "character_design")
        asset_manifest_text, asset_entries, script_loc_names = await self._build_asset_manifest(
            input_data, script_artifact, char_artifact, pr_agent, grounding_model, sid
        )
        artifacts = self._session_artifacts(input_data)

        client = self._get_client()
        timeout_s = float(Config.OPENHARNESS_TIMEOUT or 600)
        max_turns = int(Config.OPENHARNESS_MAX_TURNS or 12)
        lang = self._session_language(input_data, body=original_text)

        last_violations: List[Dict[str, Any]] = []
        last_task: Optional[Dict[str, Any]] = None
        try:
            from config import Config as _Cfg
            max_retries = max(0, min(5, int(getattr(_Cfg, "OPENHARNESS_MAX_RETRIES", MAX_CORRECTION_RETRIES) if getattr(_Cfg, "OPENHARNESS_MAX_RETRIES", MAX_CORRECTION_RETRIES) is not None else MAX_CORRECTION_RETRIES)))
        except (TypeError, ValueError):
            max_retries = MAX_CORRECTION_RETRIES
        for attempt in range(max_retries + 1):
            self._check_cancel()
            extra_instructions = (
                self._format_retry_section(last_violations, last_task)
                if (attempt > 0 and last_task is not None)
                else ""
            )
            options = {
                "input_mode": "Ref2VA",
                "language": lang,
                "extra_instructions": extra_instructions,
                "max_turns": max_turns,
                "timeout": int(timeout_s),
            }
            label = "调用智能体进行分镜与提示词改写" if attempt == 0 else f"第 {attempt}/{max_retries} 次整任务修正重试"
            self._report_progress("智能分镜改写", f"{label}（预计 1–3 分钟）...", 20)

            heartbeat_stop = asyncio.Event()
            started = time.monotonic()

            async def _heartbeat() -> None:
                pct = 20
                while not heartbeat_stop.is_set():
                    try:
                        await asyncio.wait_for(heartbeat_stop.wait(), timeout=15.0)
                    except asyncio.TimeoutError:
                        pct = min(85, pct + 3)
                        elapsed = int(time.monotonic() - started)
                        try:
                            self._report_progress("智能分镜改写", f"智能体正在全量规划与改写…（已用时 {elapsed}s）", pct)
                        except Exception:  # noqa: BLE001
                            pass

            hb_task = asyncio.create_task(_heartbeat())
            try:
                response = await client.storyboard_rewrite(
                    session_id=sid,
                    script_text=original_text,
                    asset_manifest=asset_manifest_text,
                    options=options,
                    cancellation_check=self.cancellation_check,
                )
            except OpenHarnessError as exc:
                # wrapper 退出码非 0 / 空文本 / 超时 / 模型未配置 / 服务不可达 → 阶段失败（设计 5.6）
                raise RuntimeError(f"OpenHarness 分镜阶段失败（{exc.code}）：{exc}") from exc
            finally:
                heartbeat_stop.set()
                hb_task.cancel()
                try:
                    await hb_task
                except asyncio.CancelledError:
                    pass

            self._check_cancel()
            task = response.get("result")
            client_meta = response.get("meta") if isinstance(response.get("meta"), dict) else {}
            self._report_progress("智能分镜改写", "正在校验分镜与提示词产物...", 88)
            violations, soft_notes = validate_openharness_output(
                task,
                original_text=original_text,
                artifacts=artifacts,
                asset_entries=asset_entries,
                allowed_location_names=script_loc_names,
            )
            if not violations and isinstance(task, dict):
                self._report_progress("智能分镜改写", "校验通过，正在回填产物与指纹...", 96)
                sb_payload, pr_payload = self._backfill_artifacts(
                    task, input_data, script_artifact, pr_agent, soft_notes, client_meta, sid
                )
                return {
                    "payload": sb_payload,
                    "extra_artifacts": {"prompt_rewrite": pr_payload},
                    "requires_intervention": False,
                    "stage_completed": True,
                }
            last_violations = violations or [{"code": "structure", "message": "输出不是有效 JSON 对象"}]
            last_task = task if isinstance(task, dict) else {}
            if attempt < max_retries:
                logger.info(
                    "[OpenHarnessStoryboard] session=%s weak validation failed on attempt %d/%d, retrying whole task with %d violations: %s",
                    sid, attempt + 1, max_retries, len(last_violations),
                    sorted({str(v.get("code")) for v in last_violations}),
                )

        codes = sorted({str(v.get("code")) for v in last_violations})
        sample = "；".join(str(v.get("message") or "") for v in last_violations[:5])
        if max_retries == 0:
            raise RuntimeError(
                f"OpenHarness 分镜与提示词输出未通过弱校验（已按配置不启用修正重试，违规类型：{', '.join(codes)}）。"
                f"未写入任何产物。示例问题：{sample}"
            )
        raise RuntimeError(
            f"OpenHarness 分镜与提示词输出经 {max_retries} 次整任务修正重试仍未通过弱校验"
            f"（违规类型：{', '.join(codes)}）。未写入任何产物。示例问题：{sample}"
        )


__all__ = ["OpenHarnessStoryboardAgent"]
