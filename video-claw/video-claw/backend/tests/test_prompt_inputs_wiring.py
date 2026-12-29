"""WF-08／WF-09 接线回归：首帧原文来源与 H3 场景权威描述。

只允许在既有后端容器内执行（详见 tests/conftest.py）：
  docker exec -i -e PYTHONPATH=/app -w /app video-claw-backend \
    /app/.venv/bin/python -m pytest /tmp/vc_tests -q
"""
from __future__ import annotations

from core.agents.prompt_rewrite_agent import PromptRewriteAgent
from core.agents.reference_agent import ReferenceGeneratorAgent

ORIGINAL = "第1集\n小陈走进办公室，把材料放在桌上。"


# ─────────────── WF-08：首帧原文取 meta.original_text ───────────────


def test_original_text_prefers_meta_field():
    assert ReferenceGeneratorAgent._script_original_text(
        {"meta": {"original_text": ORIGINAL}, "original_text": "顶层旧值"}
    ) == ORIGINAL


def test_original_text_falls_back_to_legacy_top_level():
    assert ReferenceGeneratorAgent._script_original_text({"original_text": "旧格式原文"}) == "旧格式原文"


def test_original_text_empty_meta_falls_back_and_tolerates_bad_input():
    assert ReferenceGeneratorAgent._script_original_text(
        {"meta": {"original_text": "   "}, "original_text": "顶层旧值"}
    ) == "顶层旧值"
    assert ReferenceGeneratorAgent._script_original_text({"meta": None}) == ""
    assert ReferenceGeneratorAgent._script_original_text(None) == ""


# ─────────────── WF-09：H3 地点字段与场景权威描述 ───────────────

STORYBOARD = {
    "episodes": [
        {
            "episode_number": 1,
            "segments": [
                {
                    "segment_id": "seg_01_01",
                    "total_duration": 8,
                    "characters": ["小陈"],
                    "location": "支行办公室",
                    "shots": [{"content": "小陈整理材料", "duration": 8}],
                },
                {
                    "segment_id": "seg_01_02",
                    "total_duration": 6,
                    "characters": [],
                    "setting": "旧字段场景",
                    "shots": [{"content": "门口有人经过", "duration": 6}],
                },
            ],
        }
    ]
}

CHARACTER_ART = {
    "characters": [{"id": "c1", "name": "小陈", "description": "三十岁客户经理，深蓝西装", "voice_description": "沉稳中年男声"}],
    "settings": [
        {"id": "s1", "name": "支行办公室", "description": "米色墙面，长条会议桌"},
        {"id": "s2", "name": "支行大厅", "description": "大理石地面，玻璃门"},
    ],
}


def test_collect_segments_reads_location_and_legacy_setting():
    segments = PromptRewriteAgent._collect_segments(STORYBOARD)
    by_id = {item["id"]: item for item in segments}
    assert by_id["seg_01_01"]["location"] == "支行办公室"
    # 旧产物只有 setting 时同样可用，且归一后不再保留 setting 键
    assert by_id["seg_01_02"]["location"] == "旧字段场景"
    assert "setting" not in by_id["seg_01_02"]


def test_authoritative_context_keeps_names_and_voice_without_descriptions():
    text = PromptRewriteAgent._authoritative_context(
        {"characters": ["小陈"], "location": "支行办公室"}, CHARACTER_ART
    )
    assert "小陈" in text and "支行办公室" in text
    assert "沉稳中年男声" in text
    # 角色外观与场景描述只作用于角色阶段生成图片，不得进入改写上下文
    assert "三十岁客户经理，深蓝西装" not in text
    assert "米色墙面，长条会议桌" not in text
    assert "大理石地面" not in text
    assert "外观一律以参考图实际画面为准" in text


def test_authoritative_context_base_modes_keep_authority_descriptions():
    base_seg = {"characters": ["小陈"], "location": "支行办公室"}
    for mode in ("T2VA", "I2VA", "FL2VA", "L2VA"):
        text = PromptRewriteAgent._authoritative_context(base_seg, CHARACTER_ART, mode)
        assert "三十岁客户经理，深蓝西装" in text
        assert "米色墙面，长条会议桌" in text
        assert "沉稳中年男声" in text
        assert "权威事实·角色与场景设定" in text


def test_authoritative_context_matches_scene_by_stable_id():
    text = PromptRewriteAgent._authoritative_context({"characters": [], "location": "s2"}, CHARACTER_ART)
    assert "支行大厅" in text
    assert "大理石地面，玻璃门" not in text


def test_authoritative_context_keeps_name_when_scene_unknown():
    text = PromptRewriteAgent._authoritative_context({"characters": [], "location": "不存在的场景"}, CHARACTER_ART)
    assert "不存在的场景" in text
    assert "米色墙面" not in text
    assert "大理石地面" not in text


def test_authoritative_context_tolerates_missing_artifact_fields():
    text = PromptRewriteAgent._authoritative_context({"characters": ["小陈"], "location": "支行办公室"}, {})
    assert "小陈" in text
    assert "支行办公室" in text
    assert PromptRewriteAgent._authoritative_context({"characters": [], "location": ""}, None) == ""


def test_first_frame_call_sites_use_helper():
    """接线守卫：两处首帧调用点必须走 `_script_original_text`。

    上面的 helper 单测在“调用点回退成 `script_json.get("original_text")`”时仍会全绿，
    这里直接检查调用点，避免接线退化不被发现。
    """
    from pathlib import Path

    import core.agents.reference_agent as mod

    source = Path(mod.__file__).read_text(encoding="utf-8-sig")
    assert 'original_text=script_json.get(' not in source
    assert source.count("original_text=self._script_original_text(script_json)") == 2


def test_authoritative_context_uses_voice_only_without_appearance():
    artifact = {
        "characters": [{
            "id": "c1",
            "name": "小陈",
            "description": "旧中文描述",
            "h3_description": "A 30-year-old Chinese bank manager with short black hair.",
            "voice_description": "A calm mid-pitched Chinese male voice at a measured pace.",
        }],
        "settings": [],
    }
    text = PromptRewriteAgent._authoritative_context({"characters": ["小陈"], "location": ""}, artifact)
    assert "A calm mid-pitched Chinese male voice" in text
    assert "A 30-year-old Chinese bank manager" not in text
    assert "旧中文描述" not in text
    assert "原始设定" not in text


def test_rewrite_prompt_files_enforce_subject_mapping_only():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "prompts"
    sys_zh = (root / "prompt_rewrite" / "system_zh.txt").read_text(encoding="utf-8")
    assert "Ref2VA" in sys_zh and "基础模式" in sys_zh
    assert "subject_definitions` 只标识" in sys_zh
    assert "一律以参考图" in sys_zh
    assert "不提供可供复述的外观/环境文案" in sys_zh
    assert "黑发、中国人面部特征" not in sys_zh
    assert "基础模式的外观一致性通过逐字复用权威事实" in sys_zh
    assert "基础模式（T2VA/I2VA/FL2VA/L2VA）：该栏用于对齐画面事实" in sys_zh
    rewrite_zh = (root / "prompt_rewrite" / "rewrite_zh.txt").read_text(encoding="utf-8")
    assert "不复述外貌" in rewrite_zh
    assert "基础模式（T2VA/I2VA/FL2VA/L2VA）按权威事实" in rewrite_zh
    judge = (root / "prompt_rewrite" / "judge_zh.txt").read_text(encoding="utf-8")
    assert "Ref2VA 模式下外观是否完全以参考图实际内容为准" in judge
    assert "基础模式下是否逐字复用" in judge
    assert "Ref2VA 模式下不得因不复述角色外貌而扣分" in judge
    task = (root / "openharness" / "storyboard_task_zh.txt").read_text(encoding="utf-8")
    assert "subject_definitions` 只写" in task
    assert "统一音色（voice_description）" in task
    assert "不得抄入 `subject_definitions`" in task


def test_duration_model_falls_back_without_pool_or_video_model(monkeypatch):
    """改写阶段不能因为资源池未就绪/具体视频模型缺失而无法运行。"""
    monkeypatch.setattr(
        PromptRewriteAgent,
        "_duration_contract",
        staticmethod(lambda *_args, **_kwargs: None),
    )
    model, contract = PromptRewriteAgent._duration_model({}, {}, "first_frame")
    assert model == ""
    assert contract is None

    model, contract = PromptRewriteAgent._duration_model(
        {"video_first_frame_model": "video-model"}, {}, "first_frame"
    )
    assert model == "video-model"
    assert contract is None


def test_require_model_fields_does_not_require_video_model_for_rewrite():
    import pytest
    from fastapi import HTTPException

    from api.routers.workflow import _require_model_fields

    values = {
        "llm_model": "llm",
        "vlm_model": "vlm",
        "image_t2i_model": "t2i",
        "image_it2i_model": "i2i",
        "video_dispatch_mode": "manual",
    }
    # 改写阶段只依赖文本/视觉模型，不因具体视频模型缺失而阻断。
    _require_model_fields(values, "prompt_rewrite")
    with pytest.raises(HTTPException):
        _require_model_fields(values, "video_generation")
