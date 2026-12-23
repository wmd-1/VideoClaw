# -*- coding: utf-8 -*-
"""ScriptWriterAgent._run_import_script 的 openharness 分支与原生回归（任务 3.1 / 3.2）。"""
from __future__ import annotations

import asyncio
import json

import pytest

from core import script_cleaning, script_import
from core.agents import script_agent as sa_mod
from core.agents.script_agent import ScriptWriterAgent


RAW_MULTI = (
    "第一集 雨夜初遇\r\n"
    "基调：温暖治愈\r\n"
    "AI 提示词：霓虹灯、雨夜冷色调\r\n"
    "角色设定：\r\n"
    "姣姣：25岁长卷发红裙\r\n"
    "陈默：28岁短发黑风衣\r\n"
    "制作说明：本场控制在1分钟内\r\n"
    "第1场 夜 外 霓虹街道\r\n"
    "△雨丝落在便利店玻璃上，姣姣推门而入。\r\n"
    "姣姣：还有热咖啡吗？\r\n"
    "第二集 清晨同行\r\n"
    "第2场 日 外 霓虹街道\r\n"
    "△雨停天亮，两人并肩走出便利店。\r\n"
    "陈默：我送你去地铁站。\r\n"
)


@pytest.fixture
def import_env(tmp_path, monkeypatch):
    code_dir = tmp_path / "code"
    code_dir.mkdir()
    from config import settings

    monkeypatch.setattr(settings, "RESULT_DIR", str(tmp_path / "result"), raising=False)
    monkeypatch.setattr(settings, "CODE_DIR", str(code_dir), raising=False)

    # 默认剧本模型 prompt 与规则清洗桩
    monkeypatch.setattr(
        sa_mod,
        "_get_script_prompt",
        lambda key, lang="zh": {
            "structure_probe": "PROMPT_STRUCTURE {candidates}",
            "scene_extract": "PROMPT_SCENE {scene_blocks}",
            "import_meta_extract": "PROMPT_META {script_text}",
        }[key],
    )

    return {"tmp_path": tmp_path}


def _make_agent(mode: str, tmp_path):
    agent = ScriptWriterAgent()
    agent.execution_root = str(tmp_path / "exec")
    session_meta = {
        "storyboard_rewrite_mode": mode,
        "file_path": "dummy.txt",
        "language": "zh",
    }
    return agent, {"session_id": "ohimp1", "llm_model": "fake-llm", "_session_meta": session_meta, "_session_owner": "alice"}


def test_oh_import_skips_cleaning_uses_raw_lines_and_meta_fallback(import_env, monkeypatch):
    tmp_path = import_env["tmp_path"]
    raw_path = tmp_path / "raw.txt"
    raw_path.write_text(RAW_MULTI, encoding="utf-8")
    agent, input_data = _make_agent("openharness", tmp_path)
    monkeypatch.setattr(agent, "_resolve_uploaded_document", lambda fp, owner: str(raw_path))

    lines = script_import.split_lines(RAW_MULTI)
    ep2_line = next(i for i, ln in enumerate(lines) if ln.strip().startswith("第二集"))
    scene1_line = next(i for i, ln in enumerate(lines) if ln.strip().startswith("第1场"))
    scene2_line = next(i for i, ln in enumerate(lines) if ln.strip().startswith("第2场"))
    candidate_lines = {item["line"] for item in script_import.detect_candidates(lines)}
    assert {scene1_line, scene2_line} <= candidate_lines

    # 间谍与模型输出：结构裁决与场景抽取返回原文行号；元信息提取返回空 dict 以触发 extract_meta 回退
    captured = {}
    clean_calls = {"clean_script": 0, "model_decisions": 0}
    orig_build = script_import.build_import_artifact

    def spy_build(raw_text, **kwargs):
        captured["raw_text"] = raw_text
        captured["llm_start_lines"] = list(kwargs.get("llm_start_lines") or [])
        captured["heading_mapping"] = dict(kwargs.get("setting_by_heading_line") or {})
        return orig_build(raw_text, **kwargs)

    def fake_query(llm, prompt, image_urls, model, safe, sid, web_search):
        if prompt.startswith("PROMPT_STRUCTURE"):
            return json.dumps({"episode_start_lines": [0, ep2_line]})
        if prompt.startswith("PROMPT_SCENE"):
            return json.dumps({"settings": [
                {"name": "霓虹街道", "heading_lines": [scene1_line]},
                {"name": "霓虹街道", "heading_lines": [scene2_line]},
            ]})
        if prompt.startswith("PROMPT_META"):
            return "{}"
        raise AssertionError(f"unexpected LLM prompt in import: {prompt[:80]}")

    monkeypatch.setattr(sa_mod.script_import, "build_import_artifact", spy_build)
    monkeypatch.setattr(sa_mod.script_import, "needs_llm_decision", lambda candidates: True)
    monkeypatch.setattr(agent, "_cancellable_query", fake_query)

    def forbidden_clean(*a, **kw):
        clean_calls["clean_script"] += 1
        raise AssertionError("openharness 模式禁止调用 script_cleaning.clean_script")

    async def forbidden_model_clean(*a, **kw):
        clean_calls["model_decisions"] += 1
        raise AssertionError("openharness 模式禁止调用 _clean_estimate_with_model")

    monkeypatch.setattr(sa_mod.script_cleaning, "clean_script", forbidden_clean)
    monkeypatch.setattr(agent, "_clean_estimate_with_model", forbidden_model_clean)

    out = asyncio.run(agent._run_import_script(input_data))
    payload = out["payload"]
    meta = payload["meta"]
    norm_raw = script_import.normalize_text(RAW_MULTI)

    assert clean_calls == {"clean_script": 0, "model_decisions": 0}
    assert captured["raw_text"] == "\n".join(lines)  # split_lines 归一换行后的原文
    assert meta["original_text"] == norm_raw
    assert captured["llm_start_lines"] == [0, ep2_line]  # 原文行号，不经 line_map
    assert captured["heading_mapping"] == {scene1_line: "霓虹街道", scene2_line: "霓虹街道"}
    # 分集 line_start 使用原文行号且第 2 集切片不含第 1 集正文、保留非镜头原文
    assert payload["episodes"][1]["line_start"] == ep2_line
    assert "第二集" in payload["episodes"][1]["content"]
    assert "AI 提示词" in meta["original_text"]
    assert "制作说明" in meta["original_text"]
    # 人物/场景清单存在，误抽的「制作说明」标签角色被剔除
    char_names = [c["name"] for c in payload["characters"]]
    assert "姣姣" in char_names and "陈默" in char_names and "制作说明" not in char_names
    assert len(payload["settings"]) >= 1
    # meta.import_summary 仅模式与跳过标记，无清洗统计
    assert meta["import_summary"] == {"mode": "openharness", "cleaning_skipped": True}
    assert "removed_lines" not in meta["import_summary"]
    assert meta["duration_budget"] == "advisory"
    assert isinstance(meta.get("duration_estimate"), dict) and meta["duration_estimate"]
    # 跳过依赖 cleaning.line_info 的标注后处理：无 overlay 标注、无 model_duration
    assert not any(item.get("overlay") for item in payload["line_annotations"] if isinstance(item, dict))
    assert not any("model_duration" in item or "spoken_text" in item for item in payload["line_annotations"] if isinstance(item, dict))
    # title / mood 回退 extract_meta（title 无则默认「上传剧本」，mood 回退 tone）
    assert meta["tone"] == "温暖治愈"
    assert payload["mood"] == "温暖治愈"
    assert payload["title"] == "上传剧本"


def test_oh_import_timecode_labels_do_not_use_cleaning_line_info(import_env, monkeypatch):
    # 时间码行 [00:00-00:10] 在无时长标签且 skip cleaning 时不应走 timecode 合计分支
    raw = "△开场镜头。\r\n[00:00-00:10] 雨景空镜。\r\n姣姣：你好。\r\n"
    p = import_env["tmp_path"] / "tc.txt"
    p.write_text(raw, encoding="utf-8")
    agent, input_data = _make_agent("openharness", import_env["tmp_path"])
    monkeypatch.setattr(agent, "_resolve_uploaded_document", lambda fp, owner: str(p))
    monkeypatch.setattr(sa_mod.script_import, "detect_candidates", lambda lines: [])
    monkeypatch.setattr(sa_mod.script_import, "needs_llm_decision", lambda candidates: False)
    monkeypatch.setattr(sa_mod.script_cleaning, "clean_script", lambda *a: (_ for _ in ()).throw(AssertionError("no clean")))
    monkeypatch.setattr(agent, "_cancellable_query", lambda *a, **kw: "{}")

    out = asyncio.run(agent._run_import_script(input_data))
    meta = out["payload"]["meta"]
    assert meta["target_duration_source"] != "timecode" and meta["target_duration_source"] not in ("script_timecode",)
    assert meta["import_summary"] == {"mode": "openharness", "cleaning_skipped": True}


def test_empty_cast_matches_native_and_native_cleaning_unchanged(import_env, monkeypatch):
    # 无显式角色/场景且模型提取为空：openharness 与原生空清单行为一致
    raw = "街边的路灯亮了。\n晚风吹过空荡的广场。\n"
    p = import_env["tmp_path"] / "empty_cast.txt"
    p.write_text(raw, encoding="utf-8")

    monkeypatch.setattr(sa_mod, "_get_script_prompt", lambda key, lang="zh": {
        "scene_extract": "PROMPT_SCENE {scene_blocks}",
        "import_meta_extract": "PROMPT_META {script_text}",
        "structure_probe": "PROMPT_STRUCTURE {candidates}",
        "clean_estimate": "PROMPT_CLEAN {payload}",
    }.get(key, "OTHER"))
    orig_clean_script = script_cleaning.clean_script
    clean_calls = {"count": 0}

    def counting_clean(text):
        clean_calls["count"] += 1
        return orig_clean_script(text)

    monkeypatch.setattr(sa_mod.script_cleaning, "clean_script", counting_clean)

    model_clean_calls = {"count": 0}

    async def spy_model_clean(*a, **kw):
        model_clean_calls["count"] += 1
        return {}

    results = {}
    for mode in ("openharness", "native"):
        agent, input_data = _make_agent(mode, import_env["tmp_path"])
        input_data = dict(input_data, session_id=f"s_{mode}")
        input_data["_session_meta"] = dict(input_data["_session_meta"], storyboard_rewrite_mode=mode)
        monkeypatch.setattr(agent, "_resolve_uploaded_document", lambda fp, owner, _p=str(p): _p)
        monkeypatch.setattr(agent, "_clean_estimate_with_model", spy_model_clean)
        monkeypatch.setattr(agent, "_cancellable_query", lambda *a, **kw: "{}")
        out = asyncio.run(agent._run_import_script(input_data))
        results[mode] = out["payload"]

    assert results["openharness"]["characters"] == results["native"]["characters"] == []
    assert results["openharness"]["settings"] == results["native"]["settings"] == []
    assert "removed_lines" in results["native"]["meta"]["import_summary"]
    assert results["openharness"]["meta"]["import_summary"]["cleaning_skipped"] is True
    assert clean_calls["count"] == 1  # 只有 native 调用了 clean_script
    assert model_clean_calls["count"] == 1  # 只有 native 尝试了模型清洗裁决

    # 原生清洗统计与模型裁决调用链保持不变
    raw2 = "第1集\nAI 提示词：电影感\n角色设定：\n老张：50岁\n△老张走进面馆。\n"
    p2 = import_env["tmp_path"] / "native_clean.txt"
    p2.write_text(raw2, encoding="utf-8")
    agent_n, input_n = _make_agent("native", import_env["tmp_path"])
    input_n["session_id"] = "native_real"
    monkeypatch.setattr(agent_n, "_resolve_uploaded_document", lambda fp, owner: str(p2))
    monkeypatch.setattr(agent_n, "_clean_estimate_with_model", spy_model_clean)
    monkeypatch.setattr(agent_n, "_cancellable_query", lambda *a, **kw: "{}")
    native_out = asyncio.run(agent_n._run_import_script(input_n))["payload"]
    assert isinstance(native_out["meta"]["import_summary"].get("removed_lines"), int)
    assert native_out["meta"]["import_summary"].get("cleaning_skipped") is not True
    assert model_clean_calls["count"] == 2  # 第二次 native 同样调用了模型清洗裁决
