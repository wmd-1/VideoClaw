# -*- coding: utf-8 -*-
"""引擎两处调整测试（openharness-upload-storyboard-rewrite 5.1 / 5.2）。"""
from __future__ import annotations

import copy
import uuid

import pytest

from api.dependencies import workflow_engine
from config import Config, settings
from core.agents.openharness_storyboard_agent import OpenHarnessStoryboardAgent
from core.agents.storyboard_agent import StoryboardAgent
from core.orchestrator import WorkflowStage, _StageRun, get_stage_order


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    code_root = tmp_path / "code"
    for sub in ("result", "temp", "work"):
        (code_root / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "CODE_DIR", str(code_root))
    monkeypatch.setattr(settings, "RESULT_DIR", str(code_root / "result"))
    monkeypatch.setattr(settings, "TEMP_DIR", str(code_root / "temp"))


def test_5_1_factory_resolves_by_session_meta(monkeypatch):
    engine = workflow_engine
    monkeypatch.setattr(Config, "OPENHARNESS_ENABLED", False)  # 全局开关后续关闭不影响已固化 openharness 会话
    assert isinstance(
        engine._resolve_stage_factory(WorkflowStage.STORYBOARD, {"storyboard_rewrite_mode": "openharness"})(),
        OpenHarnessStoryboardAgent,
    )
    monkeypatch.setattr(Config, "OPENHARNESS_ENABLED", True)
    for meta in ({"storyboard_rewrite_mode": "native"}, {}, None):
        assert isinstance(engine._resolve_stage_factory(WorkflowStage.STORYBOARD, meta)(), StoryboardAgent)
    # 其他阶段工厂不受 storyboard_rewrite_mode 影响
    for stage in WorkflowStage:
        if stage in (WorkflowStage.INIT, WorkflowStage.COMPLETED, WorkflowStage.STORYBOARD):
            continue
        if stage in engine.agent_factories:
            assert engine._resolve_stage_factory(stage, {"storyboard_rewrite_mode": "openharness"}) is engine.agent_factories[stage]


def _new_session(mode: str) -> str:
    sid = f"oh_eng_{uuid.uuid4().hex[:10]}"
    workflow_engine.create_session(
        sid,
        {"idea": "test", "storyboard_rewrite_mode": mode, "video_generation_mode": "reference"},
        owner="alice",
    )
    return sid


def _seed_storyboard_session(sid: str):
    old_sb = {"session_id": sid, "episodes": [{"episode_number": 1, "segments": [{"segment_id": "seg_01_01", "shots": [{"content": "旧镜头", "duration": 6}], "total_duration": 6}]}]}
    old_pr = {"items": [{"id": "seg_01_01", "status": "done", "rewritten_prompt": "OLD_PROMPT", "versions": [{"content": "OLD_PROMPT"}]}]}

    def apply(state):
        state.artifacts["storyboard"] = copy.deepcopy(old_sb)
        state.artifacts["prompt_rewrite"] = copy.deepcopy(old_pr)
        state.status["video_generation"] = "completed"
        state.status["prompt_rewrite"] = "completed"
        state.status["video_generation"] = "completed"
        state.stage_progress["prompt_rewrite"] = {"phase": "prompt_rewrite", "step": "已完成", "percent": 100}

    workflow_engine._mutate(sid, apply)
    return old_sb, old_pr


def _run_finish(sid: str, result: dict, monkeypatch, *, intervention=None, force_regenerate=False, fail_commit=False):
    run = _StageRun(
        session_id=sid,
        stage=WorkflowStage.STORYBOARD,
        execution_id=f"exec_{uuid.uuid4().hex[:8]}",
        background=False,
        intervention=intervention,
        force_regenerate=force_regenerate,
    )
    run.start_artifacts = copy.deepcopy(workflow_engine.get_state(sid).artifacts)
    def set_exec(state):
        state.boot_id = workflow_engine._boot_id
        state.status["storyboard"] = "running"

    workflow_engine._mutate(sid, set_exec, execution_states={
        "storyboard": {"action": "start", "execution_id": run.execution_id, "boot_id": workflow_engine._boot_id},
    })
    if fail_commit:
        def failing_commit(before, after, **kwargs):
            assert after.artifacts.get("storyboard") != before.artifacts.get("storyboard")
            assert after.artifacts.get("prompt_rewrite", {}).get("items", [{}])[0].get("rewritten_prompt") == "SHOULD_NOT_PERSIST"
            raise RuntimeError("simulated CAS commit failure")

        monkeypatch.setattr(workflow_engine, "_commit", failing_commit)
    return workflow_engine._finish_stage(run, result, result.get("payload", {}), None)


def test_5_2_normal_commit_atomic_and_status_completed(monkeypatch):
    sid = _new_session("openharness")
    _seed_storyboard_session(sid)
    new_sb = {"session_id": sid, "episodes": [{"episode_number": 1, "segments": [{"segment_id": "seg_01_01", "shots": [{"content": "新镜头", "duration": 8}], "total_duration": 8}]}], "meta": {"source": "openharness"}}
    new_pr = {"items": [{"id": "seg_01_01", "status": "done", "rewritten_prompt": "NEW_PROMPT", "selected": "", "versions": []}]}
    result = {"payload": new_sb, "extra_artifacts": {"prompt_rewrite": new_pr}, "stage_completed": True, "requires_intervention": False}

    _run_finish(sid, result, monkeypatch)
    # 清缓存重读 DB：验证双产物同次原子落库（而非只在内存缓存）
    workflow_engine._evict(sid)
    st = workflow_engine.get_state(sid)
    assert st.artifacts["storyboard"]["episodes"][0]["segments"][0]["shots"][0]["content"] == "新镜头"
    assert st.artifacts["prompt_rewrite"]["items"][0]["rewritten_prompt"] == "NEW_PROMPT"
    assert st.status["prompt_rewrite"] == "completed"
    assert st.stage_progress["prompt_rewrite"]["step"] == "已完成"
    assert st.status["storyboard"] == "completed"


def test_5_2_rerun_clears_reconfirm_stale_and_preserves_video_stale(monkeypatch):
    sid = _new_session("openharness")
    _seed_storyboard_session(sid)
    # 预先给 video_generation 放入带远端 URL 的合法 clip（避免本地文件发布守卫），使重算后仍为 completed
    def seed_video(state):
        state.artifacts["video_generation"] = {"clips": [{"id": "seg_01_01", "segment_id": "seg_01_01", "selected": "https://example.com/v1.mp4"}]}
        state.status["video_generation"] = "completed"

    workflow_engine._mutate(sid, seed_video)

    new_sb = {"session_id": sid, "episodes": [{"episode_number": 1, "segments": [{"segment_id": "seg_01_01", "shots": [{"content": "重做镜头", "duration": 9}], "total_duration": 9}]}]}
    new_pr = {"items": [{"id": "seg_01_01", "status": "done", "rewritten_prompt": "REGEN_PROMPT"}]}
    # 显式重跑第 1 集：_prune_downstream_items_for_episodes 会把 prompt_rewrite 与 video_generation 都标 stale/reconfirm
    intervention = {"regenerate_episodes": [1]}
    _run_finish(sid, {"payload": new_sb, "extra_artifacts": {"prompt_rewrite": new_pr}, "stage_completed": True}, monkeypatch, intervention=intervention)

    workflow_engine._evict(sid)
    st = workflow_engine.get_state(sid)
    assert st.artifacts["prompt_rewrite"]["items"][0]["rewritten_prompt"] == "REGEN_PROMPT"
    assert st.status["prompt_rewrite"] == "completed"
    pr_prog = st.stage_progress["prompt_rewrite"]
    for k in ("stale_episodes", "stale_reason", "stale_at"):
        assert k not in pr_prog
    # 参考图/视频阶段的既有标记语义不被 openharness 合并清除：video_generation 被重跑标为 reconfirm 并带 stale_episodes
    assert st.status["video_generation"] == "reconfirm"
    assert st.stage_progress["video_generation"]["stale_episodes"] == [1]
    assert "stale_reason" in st.stage_progress["video_generation"] and "stale_at" in st.stage_progress["video_generation"]


def test_5_2_apply_exception_rolls_back_both_artifacts(monkeypatch):
    sid = _new_session("openharness")
    old_sb, old_pr = _seed_storyboard_session(sid)

    bad_pr = {"items": [{"id": "seg_01_01", "status": "done", "rewritten_prompt": "SHOULD_NOT_PERSIST"}]}
    new_sb = {"session_id": sid, "episodes": [{"episode_number": 1, "segments": [{"segment_id": "seg_01_01", "shots": [{"content": "不应落库的新镜头", "duration": 8}], "total_duration": 8}]}]}

    with pytest.raises(RuntimeError, match="simulated CAS commit failure"):
        _run_finish(sid, {"payload": new_sb, "extra_artifacts": {"prompt_rewrite": bad_pr}, "stage_completed": True}, monkeypatch, fail_commit=True)

    workflow_engine._evict(sid)
    st = workflow_engine.get_state(sid)
    assert st.artifacts["storyboard"] == old_sb  # 分镜未写入
    assert st.artifacts["prompt_rewrite"] == old_pr  # 提示词也未写入


def test_5_2_whitelist_and_native_behavior_unchanged(monkeypatch):
    # 1) native 会话即使有 extra_artifacts 也不合并
    sid_native = _new_session("native")
    _, old_pr = _seed_storyboard_session(sid_native)
    new_sb = {"session_id": sid_native, "episodes": [{"episode_number": 1, "segments": [{"segment_id": "seg_01_01", "shots": [{"content": "原生镜头", "duration": 6}], "total_duration": 6}]}]}
    _run_finish(sid_native, {"payload": new_sb, "extra_artifacts": {"prompt_rewrite": {"items": [{"id": "seg_01_01", "rewritten_prompt": "HACK", "status": "done"}]}}, "stage_completed": True}, monkeypatch)
    st = workflow_engine.get_state(sid_native)
    # 原生 STORYBOARD 同步钩子只按既有规则把 done 条目置 pending，不被 extra_artifacts 覆盖
    assert all(it.get("rewritten_prompt") != "HACK" for it in st.artifacts["prompt_rewrite"]["items"])
    _ = old_pr

    # 2) openharness 会话白名单只放行 prompt_rewrite：其他键忽略，且非白名单阶段忽略 prompt_rewrite
    sid_oh = _new_session("openharness")
    _seed_storyboard_session(sid_oh)
    _run_finish(sid_oh, {
        "payload": {"session_id": sid_oh, "episodes": []},
        "extra_artifacts": {"script_generation": {"title": "非法注入"}, "prompt_rewrite": {"items": [{"id": "seg_01_01", "status": "done", "rewritten_prompt": "OK"}]}},
        "stage_completed": True,
    }, monkeypatch)
    st2 = workflow_engine.get_state(sid_oh)
    assert st2.artifacts["prompt_rewrite"]["items"][0]["rewritten_prompt"] == "OK"
    assert st2.artifacts.get("script_generation", {}).get("title") != "非法注入"

    # 3) 原生 Agent 无 extra_artifacts 字段时：prompt_rewrite 不被重写，按既有同步/重算规则处理
    sid_no_extra = _new_session("native")
    _, old_pr2 = _seed_storyboard_session(sid_no_extra)
    sb_only = {"session_id": sid_no_extra, "episodes": [{"episode_number": 1, "segments": [{"segment_id": "seg_01_01", "shots": [{"content": "原生分镜无 extra", "duration": 6}], "total_duration": 6}]}]}
    _run_finish(sid_no_extra, {"payload": sb_only, "stage_completed": True}, monkeypatch)
    st3 = workflow_engine.get_state(sid_no_extra)
    # 同步钩子将同 id 已完成改写条目置为 pending（原生既有行为），rewritten_prompt 文本保留
    items3 = st3.artifacts["prompt_rewrite"]["items"]
    assert len(items3) == 1 and items3[0]["rewritten_prompt"] == old_pr2["items"][0]["rewritten_prompt"]


def test_5_2_force_regenerate_with_completed_downstream_executions_commits(monkeypatch):
    """下游已有 completed 终态执行记录时，force_regenerate 原子提交不能被 CommitStale 回滚。"""
    sid = _new_session("openharness")
    _seed_storyboard_session(sid)

    # 为下游 prompt_rewrite / post_production 预置已终态 execution 记录（与 E2E 实际运行同形）
    def seed_terminal_execs(state):
        state.executions["prompt_rewrite"] = {
            "execution_id": "prev_pr_exec_001", "status": "completed", "active_items": {}, "last_items": {}, "version_candidates": {},
        }
        state.executions["post_production"] = {
            "execution_id": "prev_post_exec_001", "status": "completed", "active_items": {}, "last_items": {}, "version_candidates": {},
        }

    workflow_engine._mutate(
        sid, seed_terminal_execs,
        execution_states={
            "prompt_rewrite": {"action": "start", "execution_id": "prev_pr_exec_001", "boot_id": workflow_engine._boot_id},
            "post_production": {"action": "start", "execution_id": "prev_post_exec_001", "boot_id": workflow_engine._boot_id},
        },
    )
    # 用 finish 终态化这两笔下游执行记录（模拟已完成的真实执行层记录）
    workflow_engine._mutate(sid, lambda s: None, execution_states={
        "prompt_rewrite": {"action": "finish", "execution_id": "prev_pr_exec_001", "status": "completed"},
        "post_production": {"action": "finish", "execution_id": "prev_post_exec_001", "status": "completed"},
    })

    new_sb = {"session_id": sid, "episodes": [{"episode_number": 1, "segments": [{"segment_id": "seg_01_01", "shots": [{"content": "force重做新镜头", "duration": 9}], "total_duration": 9}]}]}
    new_pr = {"items": [{"id": "seg_01_01", "status": "done", "rewritten_prompt": "FORCE_NEW_PR"}]}
    _run_finish(
        sid,
        {"payload": new_sb, "extra_artifacts": {"prompt_rewrite": new_pr}, "stage_completed": True},
        monkeypatch, force_regenerate=True,
    )
    workflow_engine._evict(sid)
    st = workflow_engine.get_state(sid)
    assert st.artifacts["storyboard"]["episodes"][0]["segments"][0]["shots"][0]["content"] == "force重做新镜头"
    assert st.artifacts["prompt_rewrite"]["items"][0]["rewritten_prompt"] == "FORCE_NEW_PR"
    assert st.status["prompt_rewrite"] == "completed"
