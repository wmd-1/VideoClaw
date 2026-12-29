# -*- coding: utf-8 -*-
"""OpenHarness HTTP Client、弱校验器、输入组装与 OpenHarnessStoryboardAgent 单元测试（4.1–4.4）。"""
from __future__ import annotations

import asyncio
import copy
import json
import os

import httpx
import pytest

from config import Config
from core import h3_modes
from core.agents import prompt_rewrite_agent as pra_mod
from core.agents.openharness_storyboard_agent import OpenHarnessStoryboardAgent
from core.agents.prompt_rewrite_agent import PromptRewriteAgent
from core.grounding_cache import grounding_cache
from core.h3_modes import resolve_grounding_model, resolve_style_key
from core.openharness_client import OpenHarnessClient, OpenHarnessError
from core.openharness_validator import (
    expected_segment_picture_paths,
    validate_openharness_output,
)

ORIGINAL_TEXT = (
    "第一幕\n"
    "AI 提示词：雨夜霓虹风格\n"
    "△雨点敲打着便利店的玻璃，霓虹灯光在积水里晃动。\n"
    "姣姣：老板，还有热咖啡吗？\n"
    "陈默：最后一杯刚被我拿走，分你一半？\n"
    "制作备注：配乐渐强。\n"
    "两人相视一笑，窗外的雨渐渐小了。\n"
)


def _six_prompt(extra_pics: str = "") -> str:
    return (
        "subject_definitions: <Subject 1> is the convenience store in <Picture 1>. <Subject 2> is the woman in <Picture 2>. " + extra_pics + "\n"
        "summary: A 10 seconds Ref2VA video in a convenience store.\n"
        "retention_analysis: <Subject 1> is preserved throughout.\n"
        "detailed_description: [Shot 1] The woman stands by the glass door speaking. "
        "<d>老板，还有热咖啡吗？</d> At 00:05.000 [Shot 2] She smiles softly.\n"
        "overall_soundscape: Gentle rain pattering on the glass window.\n"
        "non_diegetic_music: Soft warm piano chords at a slow tempo."
    )


def make_valid_task() -> dict:
    return {
        "storyboard": {
            "episodes": [
                {
                    "episode_number": 1,
                    "episode_title": "第1集",
                    "segments": [
                        {
                            "segment_id": "seg_01_01",
                            "segment_number": 1,
                            "episode_number": 1,
                            "location": "便利店",
                            "characters": ["姣姣"],
                            "total_duration": 10,
                            "shots": [
                                {
                                    "shot_number": 1,
                                    "shot_type": "中景",
                                    "duration": 6,
                                    "unit_id": "u1",
                                    "source_unit_id": "u1",
                                    "part_index": 1,
                                    "part_count": 1,
                                    "source_text": "姣姣：老板，还有热咖啡吗？",
                                    "content": "中景缓推：姣姣：老板，还有热咖啡吗？",
                                },
                                {
                                    "shot_number": 2,
                                    "shot_type": "近景",
                                    "duration": 4,
                                    "unit_id": "u2",
                                    "source_unit_id": "u2",
                                    "part_index": 1,
                                    "part_count": 1,
                                    "source_text": "陈默：最后一杯刚被我拿走，分你一半？",
                                    "content": "近景：陈默：最后一杯刚被我拿走，分你一半？",
                                },
                            ],
                        }
                    ],
                }
            ]
        },
        "prompt_rewrite": {
            "items": [{"id": "seg_01_01", "rewritten_prompt": _six_prompt(), "input_mode": "Ref2VA"}]
        },
        "cleaning_report": {
            "ignored": [
                {"text": "第一幕", "reason": "章节标题"},
                {"text": "AI 提示词：雨夜霓虹风格", "reason": "AI提示词"},
                {"text": "制作备注：配乐渐强。", "reason": "制作备注"},
            ]
        },
        "self_check": {"order_preserved": True, "dialogue_pace_ok": True, "notes": ""},
    }


@pytest.fixture
def selected_char_art(tmp_path):
    img1 = tmp_path / "j.png"
    img2 = tmp_path / "c.png"
    img3 = tmp_path / "scene.png"
    for idx, p in enumerate((img1, img2, img3), 1):
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + (f"unique-{idx}".encode()) * 32)
    return {
        "characters": [
            {"id": "char_j", "name": "姣姣", "selected": str(img1), "description": "红裙女性", "h3_description": "25-year-old woman in a red dress", "voice_description": "soft female voice", "status": "done"},
            {"id": "char_c", "name": "陈默", "selected": str(img2), "description": "黑衣男", "status": "done"},
            {"id": "char_un", "name": "未选路人", "selected": "", "description": "不应进素材", "status": "pending"},
        ],
        "settings": [
            {"id": "set_s", "name": "便利店", "selected": str(img3), "description": "街边便利店", "status": "done"},
        ],
    }


def _artifacts(char_art) -> dict:
    return {
        "character_design": copy.deepcopy(char_art),
        "script_generation": {"meta": {"original_text": ORIGINAL_TEXT}, "settings": [{"name": "便利店"}, {"name": "雨夜天桥"}], "characters": [{"name": "姣姣"}]},
    }


# ─────────────────────── 4.1 HTTP Client ───────────────────────


def test_client_error_mapping_and_no_credential_leak():
    cancel_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/cancel"):
            cancel_paths.append(request.url.path)
            return httpx.Response(200, json={"cancelled": True})
        body = json.loads(request.content.decode("utf-8"))
        assert "api_key" not in json.dumps(body)
        # 按 options 模拟不同 wrapper 状态码
        mode = body.get("options", {}).get("mock_status")
        if mode == "502_empty":
            return httpx.Response(502, json={"detail": {"code": "oh_failed", "message": "result.text 为空"}})
        if mode == "502_exit":
            return httpx.Response(502, json={"detail": {"code": "oh_failed", "message": "oh 退出码非 0: 1"}})
        if mode == "503":
            return httpx.Response(503, json={"detail": {"code": "model_not_configured", "message": "模型未配置"}})
        if mode == "504":
            return httpx.Response(504, json={"detail": {"code": "timeout", "message": "oh 超时"}})
        if mode == "422":
            return httpx.Response(422, json={"detail": "参数错误"})
        return httpx.Response(200, json={"result": {"ok": True}, "meta": {"model": "m"}})

    transport = httpx.MockTransport(handler)
    client = OpenHarnessClient("http://oh:8002", timeout=5, max_concurrency=2, transport=transport)

    async def run():
        ok = await client.storyboard_rewrite(session_id="s", script_text="a", asset_manifest="b")
        assert ok["result"] == {"ok": True}
        for mock_mode, expected_code in [
            ("502_empty", "oh_failed"),
            ("502_exit", "oh_failed"),
            ("503", "model_not_configured"),
            ("504", "timeout"),
            ("422", "invalid_request"),
        ]:
            with pytest.raises(OpenHarnessError) as ei:
                await client.storyboard_rewrite(
                    session_id="s", script_text="a", asset_manifest="b",
                    options={"mock_status": mock_mode}, request_id=f"req_{mock_mode}",
                )
            assert ei.value.code == expected_code
        assert "/storyboard-rewrite/req_502_empty/cancel" not in cancel_paths

    asyncio.run(run())


def test_client_timeout_triggers_cancel_notify():
    cancel_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/cancel"):
            cancel_calls.append(request.url.path)
            return httpx.Response(200, json={})
        raise httpx.ReadTimeout("timed out")

    client = OpenHarnessClient("http://oh:8002", timeout=10, transport=httpx.MockTransport(handler))
    with pytest.raises(OpenHarnessError) as ei:
        asyncio.run(client.storyboard_rewrite(session_id="s", script_text="a", asset_manifest="b", request_id="to1"))
    assert ei.value.code == "timeout"
    assert cancel_calls == ["/storyboard-rewrite/to1/cancel"]


def test_client_cancellation_in_flight_aborts_and_notifies_wrapper():
    cancel_calls = []
    started_event = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/cancel"):
            cancel_calls.append(request.url.path)
            return httpx.Response(200, json={"ok": True})
        started_event.set()
        await asyncio.sleep(30)
        return httpx.Response(200, json={"result": {}})

    transport = httpx.MockTransport(handler)
    client = OpenHarnessClient("http://oh:8002", timeout=30, transport=transport)
    flag = {"stop": False}

    async def run():
        t = asyncio.create_task(client.storyboard_rewrite(
            session_id="s", script_text="a", asset_manifest="b", request_id="cancel_me",
            cancellation_check=lambda: flag["stop"],
        ))
        await started_event.wait()
        flag["stop"] = True
        with pytest.raises(RuntimeError, match="cancelled by user"):
            await asyncio.wait_for(t, timeout=3)
        assert "/storyboard-rewrite/cancel_me/cancel" in cancel_calls

    asyncio.run(run())


def test_client_concurrency_limit_semaphore():
    state = {"active": 0, "max_active": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        await asyncio.sleep(0.05)
        state["active"] -= 1
        return httpx.Response(200, json={"result": {"ok": 1}, "meta": {}})

    client = OpenHarnessClient("http://oh:8002", timeout=5, max_concurrency=1, transport=httpx.MockTransport(handler))

    async def run():
        await asyncio.gather(*[
            client.storyboard_rewrite(session_id="s", script_text="a", asset_manifest="b", request_id=f"c{i}")
            for i in range(4)
        ])

    asyncio.run(run())
    assert state["max_active"] == 1


# ─────────────────────── 4.2 弱校验器逐项正反例 ───────────────────────


def test_weak_validator_valid_passes_and_soft_pace(selected_char_art):
    task = make_valid_task()
    v, notes = validate_openharness_output(
        task, original_text=ORIGINAL_TEXT,
        artifacts=_artifacts(selected_char_art),
        asset_entries=[{"kind": "character", "name": "姣姣"}, {"kind": "setting", "name": "便利店"}],
    )
    assert v == [] and notes == []

    # 语速软校验：塞入大量台词但时长不变，不判失败只写 soft_notes
    fast = copy.deepcopy(task)
    long_line = "姣姣：" + "这句话非常长需要很多很多时间才能说完" * 5
    fast["storyboard"]["episodes"][0]["segments"][0]["shots"][0]["source_text"] = long_line
    fast["storyboard"]["episodes"][0]["segments"][0]["shots"][0]["content"] = long_line
    orig_fast = ORIGINAL_TEXT + "\n" + long_line
    # 把长台词放到原文第一处台词位置之后以保持可定位；直接替换原文段保证可定位
    orig_fast = ORIGINAL_TEXT.replace("姣姣：老板，还有热咖啡吗？", long_line)
    v2, notes2 = validate_openharness_output(
        fast, original_text=orig_fast, artifacts=_artifacts(selected_char_art), asset_entries=None
    )
    assert v2 == [] and len(notes2) == 1 and "语速偏快" in notes2[0]


@pytest.mark.parametrize(
    "case_name,mutate,expected_code",
    [
        ("structure_missing_pr", lambda t: t.pop("prompt_rewrite"), "structure"),
        ("seg_4s", lambda t: t["storyboard"]["episodes"][0]["segments"][0].update({"total_duration": 4, "shots": [{"duration": 4, "source_text": "姣姣：老板，还有热咖啡吗？", "content": "姣姣：老板，还有热咖啡吗？"}]}), "segment_duration"),
        ("seg_16s", lambda t: t["storyboard"]["episodes"][0]["segments"][0]["shots"][0].update({"duration": 16}) or t["storyboard"]["episodes"][0]["segments"][0].update({"total_duration": 20}), "segment_duration"),
        ("shot_lt_2", lambda t: (t["storyboard"]["episodes"][0]["segments"][0]["shots"][0].update({"duration": 1}), t["storyboard"]["episodes"][0]["segments"][0]["shots"][1].update({"duration": 4})), "shot_duration"),
        ("content_no_source", lambda t: t["storyboard"]["episodes"][0]["segments"][0]["shots"][0].update({"content": "姣姣买咖啡"}), "content_missing_source"),
        ("source_not_found", lambda t: t["storyboard"]["episodes"][0]["segments"][0]["shots"][0].update({"source_text": "原文没有这句", "content": "原文没有这句"}), "source_not_found"),
        ("seg_item_not_1to1", lambda t: t["prompt_rewrite"]["items"].pop(), "segment_item_mismatch"),
        ("six_section_missing", lambda t: t["prompt_rewrite"]["items"][0].update({"rewritten_prompt": "subject_definitions: a\nsummary: b"}), "prompt_section_missing"),
        ("pic_out_of_range", lambda t: t["prompt_rewrite"]["items"][0].update({"rewritten_prompt": t["prompt_rewrite"]["items"][0]["rewritten_prompt"] + " <Picture 3>"}), "picture_labels"),
        ("ignored_used_as_source", lambda t: t["storyboard"]["episodes"][0]["segments"][0]["shots"][0].update({"source_text": "第一幕", "content": "第一幕"}), "ignored_as_source"),
    ],
)
def test_weak_validator_negative_cases(selected_char_art, case_name, mutate, expected_code):
    t = make_valid_task()
    mutate(t)
    v, _ = validate_openharness_output(
        t, original_text=ORIGINAL_TEXT, artifacts=_artifacts(selected_char_art),
        asset_entries=[{"kind": "character", "name": "姣姣"}, {"kind": "setting", "name": "便利店"}],
    )
    assert any(item["code"] == expected_code for item in v), f"{case_name}: got {v}"


def test_weak_validator_order_and_location_and_over4_picture_rule(tmp_path):
    # 时序回退：后一个镜头用更早的原文
    t = make_valid_task()
    segs = t["storyboard"]["episodes"][0]["segments"]
    s0_src = segs[0]["shots"][0]["source_text"]
    s1_src = segs[0]["shots"][1]["source_text"]
    segs[0]["shots"][0].update({"source_text": s1_src, "content": "近景 " + s1_src})
    segs[0]["shots"][1].update({"source_text": s0_src, "content": "近景 " + s0_src})
    v, _ = validate_openharness_output(t, original_text=ORIGINAL_TEXT, artifacts=None)
    assert any(x["code"] == "source_order" for x in v)

    # 允许跳过非镜头原文（弱校验不做覆盖强校验）：两个不相邻来源片段只要可定位且顺序单调即通过
    t2 = make_valid_task()
    shots = t2["storyboard"]["episodes"][0]["segments"][0]["shots"]
    shots[0].update({"source_text": "△雨点敲打着便利店的玻璃", "content": "中景：△雨点敲打着便利店的玻璃"})
    shots[1].update({"source_text": "陈默：最后一杯刚被我拿走，分你一半？", "content": shots[1]["content"]})
    v2, _ = validate_openharness_output(t2, original_text=ORIGINAL_TEXT, artifacts=None)
    assert v2 == [], f"弱校验不应要求连续全覆盖: {v2}"

    # 地点判据：剧本场景名（无选中图）允许，虚构场景拦截
    t3 = make_valid_task()
    t3["storyboard"]["episodes"][0]["segments"][0]["location"] = "雨夜天桥"
    t3["prompt_rewrite"]["items"][0]["rewritten_prompt"] = t3["prompt_rewrite"]["items"][0]["rewritten_prompt"].replace("<Picture 1>", "<Picture 1>")
    # 无 artifacts 时不查 <Picture>
    v3, _ = validate_openharness_output(
        t3, original_text=ORIGINAL_TEXT, artifacts=None,
        asset_entries=[{"kind": "setting", "name": "便利店"}], allowed_location_names={"雨夜天桥"},
    )
    assert not any(x["code"] == "asset_location" for x in v3)
    t3["storyboard"]["episodes"][0]["segments"][0]["location"] = "火星基地"
    v4, _ = validate_openharness_output(
        t3, original_text=ORIGINAL_TEXT, artifacts=None,
        asset_entries=[{"kind": "setting", "name": "便利店"}], allowed_location_names={"雨夜天桥"},
    )
    assert any(x["code"] == "asset_location" for x in v4)

    # 超 4 张：1 场景 + 5 人物 -> 场景被移除，只保留前 4 个人物顺序
    chars = [{"id": f"c{i}", "name": f"人{i}", "selected": f"/img/c{i}.png"} for i in range(1, 6)]
    settings = [{"id": "s1", "name": "大厅", "selected": "/img/s1.png"}]
    art = {"character_design": {"characters": chars, "settings": settings}}
    seg = {"location": "大厅", "characters": ["人1", "人2", "人3", "人4", "人5"]}
    paths = expected_segment_picture_paths(art, seg)
    assert paths == ["/img/c1.png", "/img/c2.png", "/img/c3.png", "/img/c4.png"]


# ─────────────────────── 4.3 输入组装与 grounding 缓存 ───────────────────────


def test_input_manifest_only_selected_and_grounding_cached(selected_char_art, tmp_path, monkeypatch):
    # 隔离进程内会话缓存
    monkeypatch.setattr("core.agents.prompt_rewrite_agent.Config.H3_REWRITE_GROUNDING_ENABLED", True, raising=False)
    import config

    monkeypatch.setattr(config.Config, "H3_REWRITE_GROUNDING_ENABLED", True)
    monkeypatch.setattr(config.Config, "H3_REWRITE_VLM_MODEL", "")
    vlm_calls = []

    class FakeVLM:
        def query(self, prompt, image_paths=None, model=""):
            vlm_calls.append((list(image_paths or []), model))
            return f"客观视觉描述-{os.path.basename((image_paths or [''])[0])}"

    monkeypatch.setattr("models.vlm_client.VLM", FakeVLM)
    # 使用唯一 sid 避免与进程内既有缓存冲突
    sid = f"oh_cache_test_{os.urandom(4).hex()}"

    agent = OpenHarnessStoryboardAgent(client=object())
    input_data = {"session_id": sid, "vlm_model": "vlm-test", "_session_meta": {"storyboard_rewrite_mode": "openharness"}, "_session_artifacts": _artifacts(selected_char_art)}
    input_data["_session_artifacts"]["character_design"] = selected_char_art

    agent.pr_agent = PromptRewriteAgent()
    # 绑定实例上的 pr_agent 缓存独立（进程内 grounding_cache 是共享缓存，用唯一 sid 隔离）
    p1 = asyncio.run(agent._build_asset_manifest(
        input_data, input_data["_session_artifacts"]["script_generation"], selected_char_art,
        agent.pr_agent, "vlm-test", sid,
    ))
    manifest_text1, entries1, locs1 = p1
    assert len(vlm_calls) == 3  # 首次为 3 张选中图片调用 VLM grounding
    vlm_calls.clear()
    manifest_text1, entries1, locs1 = asyncio.run(agent._build_asset_manifest(
        input_data, input_data["_session_artifacts"]["script_generation"], selected_char_art,
        agent.pr_agent, "vlm-test", sid,
    ))
    assert vlm_calls == []  # 第二次全部命中会话级 grounding_cache，0 VLM 调用

    # 未选中人物「未选路人」不进素材清单
    assert "未选路人" not in manifest_text1
    assert all(e["name"] != "未选路人" for e in entries1)
    assert len(entries1) == 3
    # 场景在前、人物在后，<Asset N> 全局固定连续
    assert entries1[0]["kind"] == "setting" and entries1[0]["name"] == "便利店"
    assert manifest_text1.splitlines()[0].startswith("<Asset 1>：场景·便利店")
    assert "<Asset 2>" in manifest_text1 and "<Asset 3>" in manifest_text1
    assert "客观视觉描述-j.png" in manifest_text1
    assert "雨夜天桥" in locs1  # 剧本场景名进入允许集合
    # 角色/场景描述不进入改写素材清单：仅保留名称、实际画面 grounding 与音色
    assert "设定：" not in manifest_text1
    assert "统一外观规范" not in manifest_text1
    assert "红裙女性" not in manifest_text1
    assert "25-year-old woman in a red dress" not in manifest_text1
    assert "soft female voice" in manifest_text1
    assert "参考图实际画面：客观视觉描述-" in manifest_text1


# ─────────────────────── 4.4 OpenHarnessStoryboardAgent.process ───────────────────────


class MockOHClient:
    def __init__(self, items):
        self._items = list(items)
        self.calls: list[dict] = []

    async def storyboard_rewrite(self, **kwargs):
        self.calls.append(kwargs)
        item = self._items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _make_agent_for_process(selected_char_art, mock_client, monkeypatch, max_chars=5000):
    import config

    monkeypatch.setattr(config.Config, "OPENHARNESS_MAX_SCRIPT_CHARS", max_chars)
    monkeypatch.setattr(config.Config, "OPENHARNESS_BASE_URL", "http://oh:8002")
    monkeypatch.setattr(config.Config, "OPENHARNESS_TIMEOUT", 600)
    monkeypatch.setattr(config.Config, "OPENHARNESS_MAX_TURNS", 12)
    monkeypatch.setattr(config.Config, "H3_REWRITE_VLM_MODEL", "")
    monkeypatch.setattr(config.Config, "H3_REWRITE_GROUNDING_ENABLED", True)
    monkeypatch.setattr("models.vlm_client.VLM", type("V", (), {"query": lambda self, *a, **k: "画面中女子站在便利店门口"}))
    # 清除 grounding 缓存由唯一 sid 隔离
    sid = f"oh_agent_{os.urandom(5).hex()}"
    agent = OpenHarnessStoryboardAgent(client=mock_client)
    input_data = {
        "session_id": sid,
        "style": "realistic",
        "vlm_model": "vlm-1",
        "video_generation_mode": "reference",
        "_session_meta": {"storyboard_rewrite_mode": "openharness", "video_generation_mode": "reference", "style": "realistic"},
        "_session_artifacts": {**_artifacts(selected_char_art), "script_generation": {"meta": {"original_text": ORIGINAL_TEXT}, "settings": [{"name": "便利店"}], "characters": [{"name": "姣姣"}], "episodes": [{"episode_number": 1, "act_title": "第1集"}]}},
    }
    return agent, input_data


def test_agent_success_backfills_and_native_rewrite_does_not_call_llm(selected_char_art, monkeypatch):
    task = make_valid_task()
    # 非标准 segment_id 测试后端规范化 segment_id 与 items.id 同步
    task["storyboard"]["episodes"][0]["segments"][0]["segment_id"] = "model_seg_alpha"
    task["prompt_rewrite"]["items"][0]["id"] = "model_seg_alpha"
    client = MockOHClient([{"result": task, "meta": {"model": "deepseek-v4.1-flash-1017", "skill_version": "v1", "elapsed_ms": 123}}])
    agent, input_data = _make_agent_for_process(selected_char_art, client, monkeypatch)

    out = asyncio.run(agent.process(input_data))
    assert client.calls and len(client.calls) == 1  # 单次全量调用完成多镜头片段
    sb = out["payload"]
    pr = out["extra_artifacts"]["prompt_rewrite"]
    assert sb["meta"]["source"] == "openharness"
    assert len(sb["meta"]["cleaning_report"]["ignored"]) == 3
    assert sb["episodes"][0]["segments"][0]["segment_id"] == "seg_01_01"
    assert sb["episodes"][0]["segments"][0]["total_duration"] == 10
    assert len(pr["items"]) == 1
    item = pr["items"][0]
    assert item["id"] == "seg_01_01" and item["status"] == "done" and item["selected"] == ""
    assert item["input_mode"] == "Ref2VA" and item["rewritten_prompt"].startswith("subject_definitions:")
    assert item["versions"] == []

    # 指纹与 PromptRewriteAgent._input_fingerprint_parts 及 current_fingerprint 完全同源
    session_meta = input_data["_session_meta"]
    mode_vg = "reference"
    pr_agent = PromptRewriteAgent()
    video_model, contract = pr_agent._duration_model(input_data, session_meta, mode_vg)
    h3_segs = pr_agent._collect_segments(sb, model=video_model, session_override=None, contract=contract)
    scene_map = {}
    arts = {**input_data["_session_artifacts"], "storyboard": sb}
    gm = resolve_grounding_model(input_data, session_meta)
    expected_fp, expected_dims = pr_agent._input_fingerprint_parts(
        h3_segs[0], "Ref2VA", h3_segs, scene_map, arts, input_data, session_meta, grounding_model=gm
    )
    assert item["input_fingerprint"] == expected_fp
    assert item["input_dimensions"] == expected_dims
    m2, fp2, dims2 = h3_modes.current_fingerprint(
        "seg_01_01", "reference", h3_segs, scene_map, arts,
        style=resolve_style_key(input_data, session_meta), grounding_model=gm,
    )
    assert m2 == "Ref2VA" and fp2 == item["input_fingerprint"] and dims2 == item["input_dimensions"]

    # 原生 PromptRewriteAgent 进入后评估全部完成、0 次模型调用直接完成
    async def forbid_rewrite(*a, **kw):
        raise AssertionError("已完整条目不应触发原生 LLM 改写")

    pr_agent2 = PromptRewriteAgent()
    monkeypatch.setattr(pr_agent2, "_rewrite_segments", forbid_rewrite)
    native_out = asyncio.run(pr_agent2.process({
        **input_data,
        "_session_artifacts": {**input_data["_session_artifacts"], "storyboard": sb, "prompt_rewrite": pr},
    }))
    assert native_out["stage_completed"] is True
    assert native_out["payload"]["items"][0]["id"] == "seg_01_01"


def test_agent_retries_only_violations_and_bad_segment_summary(selected_char_art, monkeypatch):
    bad_task = make_valid_task()
    # 片段 1 时长改成 4 秒（违规），片段 2 时长合法但含有独有标记文本（不应被带进重试上下文）
    segs = bad_task["storyboard"]["episodes"][0]["segments"]
    s2 = copy.deepcopy(segs[0])
    s2["segment_id"] = "seg_01_02"
    s2["total_duration"] = 10
    s2["shots"] = [{"duration": 10, "source_text": "两人相视一笑，窗外的雨渐渐小了。", "content": "GOOD_ONLY_MARKER_UNIQUE_两人相视一笑，窗外的雨渐渐小了。"}]
    bad_task["storyboard"]["episodes"][0]["segments"].append(s2)
    bad_item2 = {"id": "seg_01_02", "input_mode": "Ref2VA", "rewritten_prompt": _six_prompt() + " GOOD_PROMPT_TAIL"}
    bad_task["prompt_rewrite"]["items"].append(bad_item2)
    segs[0]["total_duration"] = 4
    segs[0]["shots"] = [{"duration": 4, "source_text": "姣姣：老板，还有热咖啡吗？", "content": "中景：姣姣：老板，还有热咖啡吗？"}]

    good_task = copy.deepcopy(bad_task)
    good_task["storyboard"]["episodes"][0]["segments"][0]["total_duration"] = 10
    good_task["storyboard"]["episodes"][0]["segments"][0]["shots"] = [{"duration": 10, "source_text": "姣姣：老板，还有热咖啡吗？", "content": "中景：姣姣：老板，还有热咖啡吗？"}]

    client = MockOHClient([
        {"result": bad_task, "meta": {}},
        {"result": good_task, "meta": {"model": "m"}},
    ])
    agent, input_data = _make_agent_for_process(selected_char_art, client, monkeypatch)
    out = asyncio.run(agent.process(input_data))
    assert len(client.calls) == 2
    assert out["payload"]["meta"]["source"] == "openharness"
    extra = client.calls[1]["options"]["extra_instructions"]
    assert extra and "segment_duration" in extra and "seg_01_01" in extra
    # 只附不合规片段摘要：合规片段 2 的镜头描述独有标记不进入重试摘要（只引用相关 id 或无 seg_01_02 片段内容）
    assert "GOOD_ONLY_MARKER_UNIQUE" not in extra and "GOOD_PROMPT_TAIL" not in extra
    assert client.calls[0]["options"]["extra_instructions"] == ""


def test_agent_retry_exhaustion_writes_nothing(selected_char_art, monkeypatch):
    bad_task = make_valid_task()
    bad_task["prompt_rewrite"]["items"] = []
    client = MockOHClient([{"result": copy.deepcopy(bad_task), "meta": {}} for _ in range(3)])
    agent, input_data = _make_agent_for_process(selected_char_art, client, monkeypatch)
    with pytest.raises(RuntimeError, match="修正重试"):
        asyncio.run(agent.process(input_data))
    assert len(client.calls) == 3  # 1 初始 + 最多 2 次修正重试


def test_agent_wrapper_error_fails_fast_without_rewrite_retry(selected_char_art, monkeypatch):
    client = MockOHClient([OpenHarnessError("oh_failed", "退出码非 0 或 text 为空")])
    agent, input_data = _make_agent_for_process(selected_char_art, client, monkeypatch)
    with pytest.raises(RuntimeError, match="oh_failed"):
        asyncio.run(agent.process(input_data))
    assert len(client.calls) == 1


def test_agent_overlong_script_precheck_and_manual_intervention(selected_char_art, monkeypatch):
    client = MockOHClient([{"result": make_valid_task(), "meta": {}}])
    agent, input_data = _make_agent_for_process(selected_char_art, client, monkeypatch, max_chars=50)
    with pytest.raises(ValueError, match="独立项目"):
        asyncio.run(agent.process(input_data))
    assert client.calls == []  # 超限在调用智能体前失败，文案明确多独立项目不会合并

    # 手动编辑分镜介入：不调用 client，不返回 extra_artifacts（交由引擎既有机制置待重生成）
    edited_eps = [{"episode_number": 1, "segments": [{"segment_id": "seg_01_01", "shots": [{"content": "手改内容", "duration": 5}]}]}]
    out = asyncio.run(agent.process(input_data, intervention={"modified_storyboard": edited_eps}))
    assert out["payload"]["user_modified"] is True and out["payload"]["episodes"] == edited_eps
    assert "extra_artifacts" not in out
    assert client.calls == []
