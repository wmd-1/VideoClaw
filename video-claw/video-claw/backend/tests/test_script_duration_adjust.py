import asyncio
import copy

from core.agents.script_agent import ScriptWriterAgent


def _script(target=20):
    line = "小陈：今天手机银行的体验很顺畅，转账和缴费都只要几步就能完成。"
    return {
        "title": "测试剧本",
        "episodes": [{"episode_number": 1, "content": "\n".join([line] * 3)}],
        "characters": [],
        "settings": [],
        "meta": {
            "target_duration_seconds": target,
            "target_duration_source": "user",
            "language": "zh",
        },
    }


def test_adjust_duration_applies_and_refreshes_estimate(monkeypatch):
    agent = ScriptWriterAgent()
    script = _script(target=20)
    captured = {}
    saved = {}

    async def fake_revise(input_data, intervention):
        captured["instruction"] = input_data.get("instruction")
        captured["scope"] = input_data.get("scope")
        preview = {
            "instruction": input_data.get("instruction"),
            "scope": "all",
            "episode_number": None,
            "summary": "压缩",
            "base_version": "v1",
            "episodes": script["episodes"],
        }
        payload = copy.deepcopy(script)
        payload["pending_revision"] = preview
        return {"payload": payload, "requires_intervention": True, "stage_completed": False}

    async def fake_apply(input_data, intervention):
        assert intervention.get("confirm_removals") is True
        assert isinstance(input_data.get("pending_revision"), dict)
        return {"payload": copy.deepcopy(script), "stage_completed": True, "revision_applied": True}

    monkeypatch.setattr(agent, "_run_revise_script", fake_revise)
    monkeypatch.setattr(agent, "_run_apply_revision", fake_apply)
    monkeypatch.setattr(agent, "_save_result", lambda payload, sid, final: saved.update(payload))

    result = asyncio.run(agent._run_adjust_duration(
        {
            "session_id": "s1",
            "target_duration_seconds": 20,
            "target_duration_source": "user",
            "episodes": script["episodes"],
            "meta": script["meta"],
            "_session_artifacts": {"script_generation": script},
        },
        {"action": "adjust_duration", "policy": "compress"},
    ))

    assert result["stage_completed"] is True
    assert result["duration_adjusted"] == "compress"
    assert "压缩" in captured["instruction"]
    assert "4-6" in captured["instruction"]
    assert captured["scope"] == "all"
    assert result["payload"]["meta"].get("duration_check", {}).get("target_seconds") == 20
    assert saved, "调整结果必须落盘"


def test_adjust_duration_rejects_unknown_policy():
    agent = ScriptWriterAgent()
    try:
        asyncio.run(agent._run_adjust_duration({"session_id": "s1"}, {"policy": "keep"}))
    except ValueError as error:
        assert "compress/pad" in str(error)
    else:
        raise AssertionError("非法策略必须被拒绝")

def test_adjust_duration_needs_confirmation_does_not_save(monkeypatch):
    """审核 P0-1：手改冲突需要确认时不得当成功落盘。"""
    agent = ScriptWriterAgent()
    script = _script(target=20)
    saved = {}

    async def fake_revise(input_data, intervention):
        preview = {
            "instruction": input_data.get("instruction"),
            "scope": "all",
            "episode_number": None,
            "summary": "压缩",
            "base_version": "v1",
            "episodes": script["episodes"],
        }
        return {"payload": {**script, "pending_revision": preview}, "requires_intervention": True}

    async def fake_apply(input_data, intervention):
        return {
            "payload": {**script, "pending_revision": {"base_version": "v1"}},
            "requires_intervention": True,
            "stage_completed": False,
            "revision_needs_confirmation": True,
        }

    monkeypatch.setattr(agent, "_run_revise_script", fake_revise)
    monkeypatch.setattr(agent, "_run_apply_revision", fake_apply)
    monkeypatch.setattr(agent, "_save_result", lambda payload, sid, final: saved.update(payload))

    result = asyncio.run(agent._run_adjust_duration(
        {
            "session_id": "s1",
            "target_duration_seconds": 20,
            "episodes": script["episodes"],
            "meta": script["meta"],
        },
        {"action": "adjust_duration", "policy": "compress"},
    ))

    assert result["stage_completed"] is False
    assert result.get("revision_needs_confirmation") is True
    assert result.get("requires_intervention") is True
    assert result.get("duration_adjusted") is None
    assert not saved
    assert result["payload"].get("pending_revision")


def test_adjust_duration_writes_session_target_into_check(monkeypatch):
    """审核 P0-2：会话目标 60 必须写入 duration_check，不得沿用剧本 meta 的 20。"""
    agent = ScriptWriterAgent()
    script = _script(target=20)

    async def fake_revise(input_data, intervention):
        preview = {
            "instruction": input_data.get("instruction"),
            "scope": "all",
            "episode_number": None,
            "summary": "扩写",
            "base_version": "v1",
            "episodes": script["episodes"],
        }
        return {"payload": {**script, "pending_revision": preview}, "requires_intervention": True}

    async def fake_apply(input_data, intervention):
        return {"payload": __import__("copy").deepcopy(script), "stage_completed": True}

    monkeypatch.setattr(agent, "_run_revise_script", fake_revise)
    monkeypatch.setattr(agent, "_run_apply_revision", fake_apply)
    monkeypatch.setattr(agent, "_save_result", lambda payload, sid, final: None)

    result = asyncio.run(agent._run_adjust_duration(
        {
            "session_id": "s1",
            "target_duration_seconds": 60,
            "target_duration_source": "user",
            "episodes": script["episodes"],
            "meta": script["meta"],
        },
        {"action": "adjust_duration", "policy": "pad"},
    ))

    assert result["duration_adjusted"] == "pad"
    assert result["payload"]["meta"]["duration_check"]["target_seconds"] == 60
    assert result["payload"]["meta"]["target_duration_seconds"] == 60

