# -*- coding: utf-8 -*-
"""openharness 导入时长全本评估与片名同名角色保护回归测试（容器内 pytest 运行）。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from core import script_estimate, script_import
from core.agents.script_agent import ScriptWriterAgent
from core.openharness_client import OpenHarnessClient, OpenHarnessError


SCRIPT_KANGYANG = """《康养小秘书》
大连分行短视频分镜脚本
全片约 85–90 秒
整体风格：温暖写实。四个角色（张阿姨、小李、孙主管、康养小秘书）固定形象贯穿全片。
场景一 · 担忧
【画面】张阿姨坐在沙发上滑手机。
【台词】
张阿姨（自语）："挑哪家好？钱该怎么交？"
【AI提示词】温暖写实动画风格，中景，慈祥老年女性坐在沙发上滑动手机。
场景二 · 解答
康养小秘书："张阿姨别担心：这家评分正常；缴费走监管账户更安全。"
【AI提示词】斑海豹造型AI助手悬浮在老人面前展开面板。
"""


def _inferred_all():
    return [
        {"name": "张阿姨", "description": "老年女性", "species": "人类"},
        {"name": "康养小秘书", "description": "圆滚滚斑海豹造型AI助手，穿蓝绿色科技马甲", "species": "拟人吉祥物", "asset_kind": "other"},
        {"name": "片名幻觉假角色", "description": "x"},
    ]


def test_title_equal_speaker_and_explicit_cast_protected_but_hallucination_excluded():
    art = script_import.build_import_artifact(
        SCRIPT_KANGYANG, session_id="t_cast",
        title="康养小秘书", logline="", genre=[], mood="",
        film_type="宣传", subject_mode="人物故事",
        llm_start_lines=None, inferred_characters=_inferred_all(),
    )
    names = [c["name"] for c in art["characters"]]
    assert "康养小秘书" in names  # 有台词说话人前缀证据，豁免片名同名排除
    assert "片名幻觉假角色" in names  # 非片名同名正常保留
    # 纯片名同名幻觉（无台词/显式角色段证据）仍被排除
    art2 = script_import.build_import_artifact(
        "第一集\n张阿姨：你好。\n旁白：今天天气很好。\n",
        session_id="t_cast2", title="康养小秘书", logline="", genre=[], mood="",
        film_type="宣传", subject_mode="人物故事",
        llm_start_lines=None,
        inferred_characters=[{"name": "康养小秘书", "description": "幻觉片名"}],
    )
    assert "康养小秘书" not in [c["name"] for c in art2["characters"]]
    # 显式角色段与片名同名也保留
    art3 = script_import.build_import_artifact(
        "角色设定：康养小秘书：斑海豹吉祥物\n张阿姨：你好。\n",
        session_id="t_cast3", title="康养小秘书", logline="", genre=[], mood="",
        film_type="宣传", subject_mode="人物故事",
        llm_start_lines=None, inferred_characters=None,
    )
    assert "康养小秘书" in [c["name"] for c in art3["characters"]]


def test_oh_duration_fallback_excludes_prompt_and_music_lines():
    art = script_import.build_import_artifact(
        SCRIPT_KANGYANG, session_id="t_est", title="康养小秘书", logline="", genre=[], mood="",
        film_type="宣传", subject_mode="人物故事",
        llm_start_lines=None, inferred_characters=_inferred_all(),
    )
    meta = art["meta"]
    meta["import_summary"] = {"mode": "openharness", "cleaning_skipped": True}
    meta["target_duration_seconds"] = None
    est = script_estimate.refresh_artifact(art)
    assert est["method"] == "dialogue_fallback"
    # 只有两句台词（约 13 + 29 字），时长应在几十秒而非 289s 的逐行累加；不把 AI 提示词计入
    assert 4 <= est["total"] <= 20, est["total"]
    assert est["per_episode"][0]["lines"] == 2  # 只计了 2 条说话行，未把【AI提示词】等行算进去
    assert meta["duration_check"]["estimate_seconds"] == est["total"]


def test_apply_oh_duration_estimate_writes_llm_fields():
    art = script_import.build_import_artifact(
        SCRIPT_KANGYANG, session_id="t_est2", title="康养小秘书", logline="", genre=[], mood="",
        film_type="宣传", subject_mode="人物故事",
        llm_start_lines=None, inferred_characters=_inferred_all(),
    )
    art["meta"]["import_summary"] = {"mode": "openharness", "cleaning_skipped": True}
    art["meta"]["target_duration_seconds"] = 88
    art["meta"]["target_duration_source"] = "estimated"
    est = script_estimate.apply_oh_duration_estimate(art, {
        "estimated_total_seconds": 88, "low_seconds": 82, "high_seconds": 95,
        "rationale": "合并画面与提示词描述", "scenes": [{"name": "场景一", "seconds": 15}],
    })
    assert est["total"] == 88 and est["low"] == 82 and est["high"] == 95
    assert est["method"] == "openharness" and est["status"] == "ok"
    assert art["meta"]["duration_check"]["estimate_seconds"] == 88
    # 用户指定 40s 目标时按用户目标判定 over
    art["meta"]["target_duration_seconds"] = 40
    art["meta"]["target_duration_source"] = "user"
    est2 = script_estimate.apply_oh_duration_estimate(art, {"estimated_total_seconds": 88})
    assert est2["status"] == "over"


def test_client_estimate_duration_mock_transport():
    import json, time
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/duration-estimate"
        body = json.loads(request.content.decode("utf-8"))
        assert body["script_text"] == "剧本"
        # 故意阻塞 >0.2s 让 watcher_task 进入 asyncio.sleep(0.2) 后再返回，确定性复现 finally 取消泄漏
        time.sleep(0.35)
        return httpx.Response(200, json={"result": {"estimated_total_seconds": 88}, "meta": {"elapsed_ms": 10}})
    async def run_async_transport():
        class _AsyncTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                await asyncio.sleep(0.35)
                return httpx.Response(200, json={"result": {"estimated_total_seconds": 88}, "meta": {"elapsed_ms": 350}})
        client = OpenHarnessClient("http://oh:8002", transport=_AsyncTransport())
        return await client.estimate_duration(script_text="剧本", session_id="s1", timeout=30)
    resp = asyncio.run(run_async_transport())
    assert resp["result"]["estimated_total_seconds"] == 88

    def err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"detail": {"code": "oh_failed", "message": "bad json"}})
    bad_client = OpenHarnessClient("http://oh:8002", transport=httpx.MockTransport(err_handler))
    with pytest.raises(OpenHarnessError) as exc_info:
        asyncio.run(bad_client.estimate_duration(script_text="剧本", timeout=30))
    assert exc_info.value.code == "oh_failed"


SCRIPT_MULTI_EP = (
    "第1集\n张阿姨：这个问题怎么办？\n【AI提示词】中景描述不要计时\n"
    "第2集\n康养小秘书：使用监管账户更安全可靠，请放心操作。\n【配乐／音效】轻快旋律\n"
)


def _multi_ep_artifact() -> dict:
    art = script_import.build_import_artifact(
        SCRIPT_MULTI_EP, session_id="m_ep", title="两集演示", logline="", genre=[], mood="",
        film_type="宣传", subject_mode="人物故事", llm_start_lines=None,
        inferred_characters=[{"name": "张阿姨", "description": "老人"}, {"name": "康养小秘书", "description": "助手"}],
    )
    assert len(art["episodes"]) == 2
    art["meta"]["import_summary"] = {"mode": "openharness", "cleaning_skipped": True}
    return art


def test_oh_multi_ep_no_explicit_target_does_not_mix_total_with_per_ep_target():
    art = _multi_ep_artifact()
    art["meta"]["target_duration_seconds"] = None
    art["meta"]["target_duration_source"] = "estimated"
    est = script_estimate.apply_oh_duration_estimate(art, {
        "estimated_total_seconds": 160,
        "episode_seconds": [{"episode_number": 1, "seconds": 70}, {"episode_number": 2, "seconds": 90}],
    })
    assert est["total"] == 160 and est["status"] == "ok"
    assert [item["status"] for item in est["per_episode"]] == ["ok", "ok"]
    assert art["meta"]["target_duration_seconds"] is None  # 不把整本 160 写进每集目标字段
    assert art["meta"]["duration_check"]["target_seconds"] is None
    assert art["meta"]["duration_check"]["estimate_seconds"] == 160
    assert art["meta"]["duration_check"]["status"] == est["status"]


def test_oh_multi_ep_per_episode_overrides_and_aggregated_status():
    art = _multi_ep_artifact()
    art["meta"]["target_duration_seconds"] = 80
    art["meta"]["target_duration_source"] = "script_label"
    art["meta"]["target_duration_by_episode"] = {"1": {"seconds": 60}, "2": {"seconds": 130}}
    est = script_estimate.apply_oh_duration_estimate(art, {
        "estimated_total_seconds": 200,
        "episode_seconds": [{"episode_number": 1, "seconds": 100}, {"episode_number": 2, "seconds": 100}],
    })
    # 第1集 100 对每集覆盖目标 60 -> over；第2集 100 对 130 -> ok；顶层由 per_episode 汇总为 over
    assert [item["status"] for item in est["per_episode"]] == ["over", "ok"]
    assert est["status"] == "over" and art["meta"]["duration_check"]["status"] == "over"
    assert est["total"] == sum(item["total"] for item in est["per_episode"])


def test_oh_multi_ep_manual_edit_refresh_consistent_and_keeps_target_semantics():
    art = _multi_ep_artifact()
    art["meta"]["target_duration_seconds"] = None
    art["meta"]["target_duration_source"] = "estimated"
    script_estimate.apply_oh_duration_estimate(art, {
        "estimated_total_seconds": 160, "episode_seconds": [{"episode_number": 1, "seconds": 70}, {"episode_number": 2, "seconds": 90}],
    })
    # 手改第 2 集加长台词后刷新
    art["episodes"][1]["content"] += "\n张阿姨：那真是太好了，以后交费用再也不用担心算错了。"
    est = script_estimate.refresh_artifact(art)
    assert est["method"] == "dialogue_fallback"
    assert art["meta"]["target_duration_seconds"] is None
    assert est["total"] == sum(item["total"] for item in est["per_episode"])
    assert est["status"] == "ok" and art["meta"]["duration_check"]["status"] == "ok"


def _run_import_agent(monkeypatch, tmp_path, oh_behavior, session_meta_extra=None):
    import config
    monkeypatch.setattr(config.Config, "OPENHARNESS_BASE_URL", "http://oh:8002", raising=False)
    monkeypatch.setattr(config.Config, "OPENHARNESS_TIMEOUT", 60, raising=False)
    monkeypatch.setattr(config.Config, "OPENHARNESS_MAX_CONCURRENCY", 2, raising=False)

    if isinstance(oh_behavior, dict):
        async def _ok(self, **kwargs):
            return {"result": oh_behavior, "meta": {}}
        monkeypatch.setattr(OpenHarnessClient, "estimate_duration", _ok)
    else:
        async def _fail(self, **kwargs):
            raise OpenHarnessError("timeout", "模拟超时")
        monkeypatch.setattr(OpenHarnessClient, "estimate_duration", _fail)

    meta_llm_json = '{"characters": [{"name": "张阿姨", "description": "老年女性", "species": "人类"}, {"name": "康养小秘书", "description": "圆滚滚斑海豹AI助手", "species": "拟人吉祥物"}], "settings": [], "title": "康养小秘书"}'
    monkeypatch.setattr(ScriptWriterAgent, "_cancellable_query", lambda self, *a, **k: meta_llm_json, raising=False)

    upload_file = tmp_path / "kangyang.txt"
    upload_file.write_text(SCRIPT_KANGYANG, encoding="utf-8")

    import models.file_reader as fr_mod
    monkeypatch.setattr(fr_mod.FileReader, "extract_text", staticmethod(lambda p: Path(p).read_text(encoding="utf-8")))

    agent = ScriptWriterAgent()
    monkeypatch.setattr(agent, "_resolve_uploaded_document", lambda fp, owner: str(upload_file))
    monkeypatch.setattr(agent, "_save_result", lambda payload, sid, is_zh: None)
    monkeypatch.setattr(script_import, "needs_llm_decision", lambda c: False)
    monkeypatch.setattr(agent, "_scene_blocks", lambda lines, c: [])

    input_data = {
        "session_id": "oh_dur_import",
        "llm_model": "mock-llm",
        "file_path": "kangyang.txt",
        "_session_owner": "wmd",
        "_session_meta": {"storyboard_rewrite_mode": "openharness", "file_path": "kangyang.txt", **(session_meta_extra or {})},
    }
    out = asyncio.run(agent._run_import_script(input_data))
    return out


def test_import_oh_uses_oh_duration_estimate_and_keeps_kangyang(monkeypatch, tmp_path):
    out = _run_import_agent(monkeypatch, tmp_path, {
        "estimated_total_seconds": 86, "low_seconds": 80, "high_seconds": 92, "rationale": "全本综合评估",
    })
    art = out["payload"]
    assert out["stage_completed"] is True
    names = [c["name"] for c in art["characters"]]
    assert "康养小秘书" in names and "张阿姨" in names
    est = art["meta"]["duration_estimate"]
    assert est["method"] == "openharness" and est["total"] == 86 and est["low"] == 80
    assert art["meta"]["duration_check"]["status"] == "ok"
    assert art["meta"]["duration_check"]["estimate_seconds"] == 86


def test_import_oh_fallback_when_sidecar_duration_fails(monkeypatch, tmp_path):
    out = _run_import_agent(monkeypatch, tmp_path, None)
    art = out["payload"]
    assert out["stage_completed"] is True
    assert "康养小秘书" in [c["name"] for c in art["characters"]]
    est = art["meta"]["duration_estimate"]
    assert est["method"] == "dialogue_fallback" and 4 <= est["total"] <= 20
    assert art["meta"]["duration_check"]["status"] != "over"  # 不再套默认 20s 误判 over


def test_import_oh_user_target_per_episode_applied(monkeypatch, tmp_path):
    out = _run_import_agent(monkeypatch, tmp_path, {
        "estimated_total_seconds": 100, "episode_seconds": [{"episode_number": 1, "seconds": 50}, {"episode_number": 2, "seconds": 50}],
    }, session_meta_extra={"target_duration_seconds": 20})
    art = out["payload"]
    # 用户填写的每集 20s 保持原值不被整本总时长覆盖；单集估算 100 对目标 20 判 over
    assert art["meta"]["target_duration_seconds"] == 20
    assert art["meta"]["target_duration_source"] == "user"
    assert art["meta"]["duration_estimate"]["total"] == 100
    assert art["meta"]["duration_check"]["status"] == "over"


def test_max_retries_config_normalize_and_env(monkeypatch):
    import config as config_module
    from config import _coerce_config
    c = _coerce_config({})
    assert c["openharness"]["max_retries"] == 2
    assert _coerce_config({"openharness": {"max_retries": 0}})["openharness"]["max_retries"] == 0
    assert _coerce_config({"openharness": {"max_retries": -3}})["openharness"]["max_retries"] == 0
    assert _coerce_config({"openharness": {"max_retries": 99}})["openharness"]["max_retries"] == 5
    monkeypatch.setenv("VC_OPENHARNESS__MAX_RETRIES", "1")
    env_cfg, _ = config_module._apply_env_overrides(_coerce_config({"openharness": {"max_retries": 2}}))
    assert env_cfg["openharness"]["max_retries"] == 1


def test_agent_respects_configured_max_retries(monkeypatch, tmp_path):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_openharness_storyboard_agent as base
    import config
    from core.agents import openharness_storyboard_agent as mod

    monkeypatch.setattr(
        mod, "validate_openharness_output",
        lambda *a, **k: ([{"code": "content_missing_source", "message": "mock violation", "segment_id": "seg_01_01"}], []),
    )
    # 预造合法资产参考图（复用 base fixture 的 selected_char_art 逻辑）
    art_dir = tmp_path / "assets"
    art_dir.mkdir()
    paths = []
    for i in range(2):
        p = art_dir / f"c{i}.png"
        p.write_bytes(f"fake-png-{i}".encode())
        paths.append(str(p))
    char_art = {"characters": [{"name": "姣姣", "selected": paths[0], "description": "d"}], "settings": []}

    # max_retries = 0 -> 只调用 1 次且不写产物直接报错
    monkeypatch.setattr(config.Config, "OPENHARNESS_MAX_RETRIES", 0, raising=False)
    client0 = base.MockOHClient([{"result": base.make_valid_task(), "meta": {}} for _ in range(5)])
    agent0, input0 = base._make_agent_for_process(char_art, client0, monkeypatch, max_chars=5000)
    with pytest.raises(RuntimeError, match="不启用修正重试"):
        asyncio.run(agent0.process(input0))
    assert len(client0.calls) == 1

    # max_retries = 1 -> 初始 1 次 + 重试 1 次 = 2 次调用
    monkeypatch.setattr(config.Config, "OPENHARNESS_MAX_RETRIES", 1, raising=False)
    client1 = base.MockOHClient([{"result": base.make_valid_task(), "meta": {}} for _ in range(5)])
    agent1, input1 = base._make_agent_for_process(char_art, client1, monkeypatch, max_chars=5000)
    with pytest.raises(RuntimeError, match="1 次整任务修正重试"):
        asyncio.run(agent1.process(input1))
    assert len(client1.calls) == 2


def _validate_with_task(task, original=None):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_openharness_storyboard_agent as base
    from core.openharness_validator import validate_openharness_output
    orig = original if original is not None else base.ORIGINAL_TEXT
    # 构造满足场景/参考图/人物校验的最小 artifacts 与允许地点（复用原测试默认口径）
    chars = ["姣姣"] if task["storyboard"]["episodes"][0]["segments"][0].get("characters") == ["姣姣"] else None
    violations, notes = validate_openharness_output(
        task,
        original_text=orig,
        artifacts=None,
        asset_entries=None,
        allowed_location_names={"便利店"},
    )
    return [v["code"] for v in violations], notes


def test_validator_tolerates_period_continuation_and_curly_quotes():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_openharness_storyboard_agent as base
    from core.openharness_validator import validate_openharness_output

    def run_codes(task, orig=base.ORIGINAL_TEXT):
        v, notes = validate_openharness_output(task, original_text=orig, artifacts=None, asset_entries=None, allowed_location_names={"便利店"})
        return [x["code"] for x in v], notes

    # 基线正常通过
    codes, _ = run_codes(base.make_valid_task())
    assert not codes, codes

    # 1) 末尾句号/问号被改为逗号续写音效细节（真实迁移样本形态）-> 宽容通过并记 soft note
    t1 = base.make_valid_task()
    shots = t1["storyboard"]["episodes"][0]["segments"][0]["shots"]
    shots[0]["content"] = "中景缓推：姣姣：老板，还有热咖啡吗，镜头推近手机付款页"
    shots[1]["content"] = "近景：陈默：最后一杯刚被我拿走，分你一半，陈默笑着递过杯子"
    codes, notes = run_codes(t1)
    assert "content_missing_source" not in codes, (codes, notes)
    assert sum("末尾标点被续写替换" in n for n in notes) == 2, notes

    # 2) source_text 用弯引号替代原文直引号 -> 归一定位通过不判 source_not_found
    orig2 = base.ORIGINAL_TEXT + '张阿姨说："缴费走监管账户。"\n'
    t2 = base.make_valid_task()
    shots2 = t2["storyboard"]["episodes"][0]["segments"][0]["shots"]
    shots2[1]["source_text"] = '张阿姨说：“缴费走监管账户。”'
    shots2[1]["content"] = '近景：张阿姨说：“缴费走监管账户。”'
    codes2, notes2 = run_codes(t2, orig2)
    assert "source_not_found" not in codes2 and "source_order" not in codes2, (codes2, notes2)
    assert any("弯直引号归一" in n for n in notes2), notes2

    # 3) 真概括改写原文（source_text 定位不到）仍判 source_not_found 硬违规
    t3 = base.make_valid_task()
    shots3 = t3["storyboard"]["episodes"][0]["segments"][0]["shots"]
    shots3[0]["source_text"] = "姣姣问老板能不能给她换一杯冰美式"
    shots3[0]["content"] = "中景：姣姣问老板能不能给她换一杯冰美式"
    codes3, _ = run_codes(t3)
    assert "source_not_found" in codes3, codes3

    # 4) content 把原句主体改写掉仍判 content_missing_source 硬违规
    t4 = base.make_valid_task()
    shots4 = t4["storyboard"]["episodes"][0]["segments"][0]["shots"]
    shots4[0]["content"] = "中景：老人在店里买咖啡聊天"
    codes4, _ = run_codes(t4)
    assert "content_missing_source" in codes4, codes4


def test_validator_ignored_list_quote_normalization_consistency():
    import copy, sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_openharness_storyboard_agent as base
    from core.openharness_validator import validate_openharness_output

    orig2 = base.ORIGINAL_TEXT + '画外音："注意安全"\n'
    t = copy.deepcopy(base.make_valid_task())
    t["cleaning_report"]["ignored"].append({"text": '画外音："注意安全"', "reason": "纯语音"})
    shots = t["storyboard"]["episodes"][0]["segments"][0]["shots"]
    shots[1]["source_text"] = "画外音：“注意安全”"
    shots[1]["content"] = "近景：画外音：“注意安全”"
    v, _ = validate_openharness_output(t, original_text=orig2, artifacts=None, asset_entries=None, allowed_location_names={"便利店"})
    codes = [x["code"] for x in v]
    assert "ignored_as_source" in codes, codes  # 弯引号改写不能绕过忽略清单检测
