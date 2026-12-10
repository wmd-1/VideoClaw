"""金标回归：五模式官方句式样例在确定性校验器下必须零违规。"""
from __future__ import annotations

import json
from pathlib import Path

from core.agents.prompt_rewrite_agent import _validate_h3_prompt

CASES = Path(__file__).resolve().parent / "fixtures" / "h3_rewrite" / "cases.json"
REF_GUIDE = Path(__file__).resolve().parents[1] / "prompts" / "prompt_rewrite" / "references" / "ref-en.txt"


def test_golden_cases_pass_deterministic_validation():
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    assert {case["mode"] for case in cases} == {"T2VA", "I2VA", "FL2VA", "L2VA", "Ref2VA"}
    for case in cases:
        violations = _validate_h3_prompt(
            case["prompt"], case["mode"], case["duration"],
            picture_count=case["picture_count"],
        )
        assert violations == [], f"{case['name']}: {violations}"


def test_official_ref2va_complete_example_has_no_timeline_violations():
    """官方 ref-en §7 Complete Example 原文过校验器。

    retention_analysis 的 "(appears in [Shot 1], [Shot 2])" 是引用而非镜头头，不得被判为
    缺切点；示例本身未声明总时长，故只断言时间轴类违规（金标样例不得简化官方句式）。
    """
    lines = REF_GUIDE.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("subject_definitions:") and i > 300)
    end = next(i for i in range(start, len(lines)) if lines[i].startswith("non_diegetic_music:"))
    prompt = "\n".join(lines[start:end + 1])
    violations = _validate_h3_prompt(prompt, "Ref2VA", 8, picture_count=4)
    timeline = [item for item in violations if "cut time" in item or "时间点" in item]
    assert timeline == [], timeline


def test_golden_cases_stay_in_repository():
    assert CASES.is_file()
    assert "tmp_verify" not in str(CASES)
