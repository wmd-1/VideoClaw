"""C3 本机可完成项：解析失败不得当成功、事实/修订优先级。"""
from __future__ import annotations

import asyncio

from core.agents.prompt_rewrite_agent import PromptRewriteAgent


def _segment() -> dict:
    return {
        "id": "seg_01_01",
        "name": "第1集-片段1",
        "index": 1,
        "episode": 1,
        "shot_content": "小陈站在银行大堂",
        "duration": 5,
        "characters": [],
        "location": "银行大堂",
    }


def test_rewrite_one_last_attempt_rejects_output_without_field_marker(monkeypatch):
    """末次只改写不校验仍有最小门槛：句中出现字段名或完全没有字段名的输出都不是提示词，不得采用。"""
    agent = PromptRewriteAgent()
    monkeypatch.setattr(agent, "_check_cancel", lambda: None)
    calls: list = []
    # 字段名只出现在句子中间（不是行首字段标签）：按行首门槛不得采用
    reply = "抱歉，我无法按 integrated_multimodal_description: 的结构输出。这不是合法提示词。"

    def query(system_prompt, guide, request_text, llm_model):
        calls.append(request_text)
        return reply

    monkeypatch.setattr(agent, "_query_llm", query)

    sections = PromptRewriteAgent._render_sections("", "小陈站立", "", [], "")
    rewritten, violations, rejected, _quality = asyncio.run(agent._rewrite_one(
        _segment(), "I2VA", "system", "guide", "fake-model", sections,
    ))
    assert rewritten == "", "句中出现字段名的废稿不得采用"
    assert violations
    assert reply in rejected
    assert len(calls) == 3, "首次 + 2 次回喂重试，末次不采用后也不再重试"
    assert "被拒草稿" in calls[1]
    assert "被拒草稿" not in calls[2], "连续两轮问题清单相同 → 回退为不带草稿的完整重写"


def test_rewrite_one_last_attempt_adopts_unvalidated_output_with_fields(monkeypatch):
    """末次只改写不校验：带字段名但切点不合规的输出直接采用，违规清单仅作诊断。"""
    agent = PromptRewriteAgent()
    monkeypatch.setattr(agent, "_check_cancel", lambda: None)
    calls: list = []
    # 有必填字段，但 [Shot 2] 没有切点：结构可用、时间轴不合规
    draft = (
        "**integrated_multimodal_description:** [Shot 1] A young man stands in a bank hall for 5 seconds. "
        "[Shot 2] The camera cuts to a counter.\n"
        "overall_soundscape: Quiet interior room tone.\n"
        "non_diegetic_music: N/A\n"
    )

    def query(system_prompt, guide, request_text, llm_model):
        calls.append(request_text)
        return draft

    monkeypatch.setattr(agent, "_query_llm", query)
    sections = PromptRewriteAgent._render_sections("", "小陈站立", "", [], "")
    rewritten, violations, rejected, _quality = asyncio.run(agent._rewrite_one(
        _segment(), "T2VA", "system", "guide", "fake-model", sections,
    ))
    assert rewritten.startswith("integrated_multimodal_description:"), "加粗字段名已还原为裸字段名"
    assert any("缺少严格递增的 cut time" in item for item in violations)
    assert rejected == ""
    assert len(calls) == 3, "前两次仍校验回喂，末次采用后不再重试"


def test_rewrite_one_earlier_attempts_are_still_validated(monkeypatch):
    """只改写不校验只作用于末次：前序调用通过校验即返回，不等到末次。"""
    agent = PromptRewriteAgent()
    monkeypatch.setattr(agent, "_check_cancel", lambda: None)
    outputs = ["not a valid prompt", (
        "integrated_multimodal_description: [Shot 1] A young man stands in a bank hall for 5 seconds.\n"
        "overall_soundscape: Quiet interior room tone.\n"
        "non_diegetic_music: N/A\n"
    )]
    calls: list = []

    def query(system_prompt, guide, request_text, llm_model):
        calls.append(request_text)
        return outputs[len(calls) - 1]

    monkeypatch.setattr(agent, "_query_llm", query)
    sections = PromptRewriteAgent._render_sections("", "小陈站立", "", [], "")
    rewritten, violations, _, _quality = asyncio.run(agent._rewrite_one(
        _segment(), "T2VA", "system", "guide", "fake-model", sections,
    ))
    assert rewritten == outputs[1].strip()
    assert violations == []
    assert len(calls) == 2


def test_rewrite_segment_failure_marks_item_failed_without_version(monkeypatch):
    agent = PromptRewriteAgent()
    monkeypatch.setattr(agent, "_check_cancel", lambda: None)
    monkeypatch.setattr(agent, "_report_progress", lambda *a, **k: None)
    monkeypatch.setattr(agent, "_session_meta", lambda input_data: {})
    monkeypatch.setattr(agent, "_session_artifacts", lambda input_data: {})
    monkeypatch.setattr(agent, "_load_guide", lambda mode: "")
    monkeypatch.setattr(agent, "_grounding_describe", lambda *a, **k: ("", []))

    long_rejected = "x" * 5000

    async def failed_rewrite(segment, mode, system_prompt, guide, llm_model, sections,
                             picture_count=None, **kwargs):
        return "", ["缺少必填字段：镜头运动"], long_rejected, None

    monkeypatch.setattr(agent, "_rewrite_one", failed_rewrite)
    result = asyncio.run(agent._rewrite_segments(
        [_segment()], {"video_generation_mode": "first_frame"}, {},
    ))
    item = result["seg_01_01"]
    assert item["status"] == "failed"
    assert item["rewritten_prompt"] == ""
    assert item["rejected_output"] == long_rejected[:2000]
    assert item["rejected_output_truncated"] is True
    assert item["versions"] == []
    assert "结构校验未通过" in item["error"]


def test_fact_grounding_user_revision_order_and_conflict_rule():
    agent = PromptRewriteAgent()
    sections = PromptRewriteAgent._render_sections(
        authoritative="【权威事实】\n银行大堂白天营业，小陈穿制服",
        shot_content="小陈站在大堂中央",
        user_section="【用户修改】\n把时间改为夜晚",
        continuity_summaries=["上一镜：小陈推门进入"],
        grounding_desc="首帧：小陈站在白天营业的银行大堂",
    )
    request = agent._build_request_text(_segment(), "FL2VA", sections)

    order = [
        request.index("银行大堂白天营业"),
        request.index("小陈站在大堂中央"),
        request.index("首帧：小陈站在白天营业"),
        request.index("把时间改为夜晚"),
        request.index("上一镜：小陈推门进入"),
    ]
    assert order == sorted(order), "事实→当前分镜→参考图→用户修改→连续性的顺序不得改变"
    assert "被固定的首帧/尾帧必须严格一致" in request
    assert "用户修改只作用于未被固定帧之间的时间轴" in request
    assert request.count("把时间改为夜晚") == 1


def test_h3_guides_do_not_teach_forbidden_abstract_words():
    """仅锁 H3 改写指南（base-en/ref-en）；style/reference/video 模板不在该调用链。"""
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1]
    if not (backend / "prompts").is_dir():
        backend = Path("/app")
    for name in ("base-en.txt", "ref-en.txt"):
        text = (backend / "prompts/prompt_rewrite/references" / name).read_text(encoding="utf-8").lower()
        assert "cinematic" not in text
        assert "beautiful" not in text


def test_duration_validator_accepts_only_matching_seconds():
    from core.agents.prompt_rewrite_agent import _validate_h3_prompt

    def _violations(time_text: str) -> list:
        return _validate_h3_prompt(
            "integrated_multimodal_description: [Shot 1] ...\n"
            "overall_soundscape: ...\n"
            f"non_diegetic_music: ... {time_text} the scene ends.",
            "I2VA", 5,
        )

    for accepted in ("5 seconds", "5 secs", "5.00s", "By the 5.00-second mark"):
        assert not any("总时长" in item for item in _violations(accepted)), accepted
    for rejected in ("5.5 seconds", "5.9s", "5.50 secs", "4.9s"):
        assert any("总时长" in item for item in _violations(rejected)), rejected
