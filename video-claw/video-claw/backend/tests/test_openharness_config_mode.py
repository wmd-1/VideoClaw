# -*- coding: utf-8 -*-
"""OpenHarness 配置链路六触点、start_project 模式固化与 /api/config 可见性测试。

对应 OpenSpec 变更 openharness-upload-storyboard-rewrite 任务 2.1 / 2.2 / 2.3。
只允许在既有 Docker 测试环境中执行。
"""
from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config as config_module
from api.routers import configuration as config_router
from api.routers import workflow as workflow_mod
from config import Config
from core.identity import CurrentUser, get_current_user
from core.orchestrator import SESSION_META_KEYS, WorkflowEngine


@pytest.fixture
def clean_oh_env(monkeypatch):
    """隔离 openharness 环境变量并阻止配置文件落盘。"""
    for key in list(__import__("os").environ):
        if key.startswith("VC_OPENHARNESS"):
            monkeypatch.delenv(key, raising=False)
    written = {}
    monkeypatch.setattr(config_module, "_write_config_file", lambda data: written.update(copy.deepcopy(data)))
    monkeypatch.setattr(config_module, "_validate_effective_config", lambda data: None)
    from core import video_send_gate

    monkeypatch.setattr(video_send_gate, "guard_configuration", lambda *a, **kw: None)
    baseline = copy.deepcopy(config_module.DEFAULT_CONFIG)
    monkeypatch.setattr(config_module, "_FILE_CONFIG_VALUES", copy.deepcopy(baseline))
    # _update_config_locked 会直接改写 Config 多个类属性与模块全局，monkeypatch 无法自动回滚；
    # 这里显式快照并在 fixture 结束时全量恢复，防止污染后续测试（如 MinIO/数据库配置）。
    saved_cls_attrs = {
        k: copy.deepcopy(v)
        for k, v in Config.__dict__.items()
        if k.isupper() and not isinstance(v, (classmethod, staticmethod))
    }
    saved_module_globals = {
        name: copy.deepcopy(getattr(config_module, name))
        for name in ("CONFIG_VALUES", "CONFIG_ENV_INFO", "_FILE_CONFIG_VALUES")
        if hasattr(config_module, name)
    }
    try:
        yield {"written": written, "baseline": baseline}
    finally:
        for k, v in saved_cls_attrs.items():
            setattr(Config, k, v)
        for name, val in saved_module_globals.items():
            setattr(config_module, name, val)


def test_oh_coerce_normalization_and_clamps():
    coerced = config_module._coerce_config(
        {
            "openharness": {
                "enabled": "yes",
                "base_url": " http://sidecar:8002/ ",
                "timeout": 5,
                "max_turns": 99,
                "max_concurrency": 9,
                "max_script_chars": -3,
            }
        }
    )
    oh = coerced["openharness"]
    assert oh["enabled"] is True
    assert oh["base_url"] == "http://sidecar:8002"
    assert oh["timeout"] == 10
    assert oh["max_turns"] == 20
    assert oh["max_concurrency"] == 4
    assert oh["max_script_chars"] == 0

    coerced2 = config_module._coerce_config({"openharness": {"enabled": 0, "max_turns": "bad"}})
    assert coerced2["openharness"]["enabled"] is False
    assert coerced2["openharness"]["max_turns"] == 12
    # 默认配置自带 openharness 段
    assert config_module._coerce_config({})["openharness"]["enabled"] is False
    assert Config.OPENHARNESS_MAX_SCRIPT_CHARS == 5000


def test_oh_env_overrides_and_save_strip_and_runtime_refresh(clean_oh_env, monkeypatch):
    # 1) env 覆盖生效（含未识别子键不触发白名单告警）
    env = {
        "VC_OPENHARNESS__ENABLED": "true",
        "VC_OPENHARNESS__BASE_URL": "http://oh-env:8002",
        "VC_OPENHARNESS__TIMEOUT": "300",
        "VC_OPENHARNESS__MAX_TURNS": "30",
        "VC_OPENHARNESS__MAX_CONCURRENCY": "99",
        "VC_OPENHARNESS__MAX_SCRIPT_CHARS": "2500",
        "VC_OPENHARNESS__UNKNOWN": "x",
    }
    monkeypatch.setattr(config_module, "_load_env_sources", lambda: env)
    warnings = []
    monkeypatch.setattr(config_module.logger, "warning", lambda msg, *a, **k: warnings.append(str(msg)))
    effective, env_info = config_module._apply_env_overrides(
        copy.deepcopy(config_module.DEFAULT_CONFIG)
    )
    assert effective["openharness"]["enabled"] is True
    assert effective["openharness"]["base_url"] == "http://oh-env:8002"
    assert effective["openharness"]["timeout"] == 300
    assert effective["openharness"]["max_turns"] == 20  # 1-20 钳制
    assert effective["openharness"]["max_concurrency"] == 4  # 1-4 钳制
    assert effective["openharness"]["max_script_chars"] == 2500
    for f in ("enabled", "base_url", "timeout", "max_turns", "max_concurrency", "max_script_chars"):
        assert f"openharness.{f}" in env_info["fields"]
    assert not any("VC_OPENHARNESS_" in w for w in warnings), f"误报未识别变量: {warnings}"

    # 2) 保存时剥离 env 覆盖值：页面把 enabled 改成 True/timeout 改成 400，落盘文件视图仍恢复文件原值
    file_view = copy.deepcopy(config_module.DEFAULT_CONFIG)
    file_view["openharness"]["enabled"] = False
    file_view["openharness"]["timeout"] = 600
    page_values = copy.deepcopy(effective)
    page_values["openharness"]["timeout"] = 400
    stripped = config_module._strip_env_overridden(page_values, env_info, file_view)
    assert stripped["openharness"]["enabled"] is False  # env=True 不写回文件
    assert stripped["openharness"]["timeout"] == 600  # 文件原值 600 保留，不被页面或 env 覆盖
    assert stripped["openharness"]["base_url"] == file_view["openharness"]["base_url"]

    # 3) Config._update_config_locked 运行时刷新（无 env 覆盖时页面保存立即更新显式属性）
    monkeypatch.setattr(config_module, "_load_env_sources", lambda: {})
    monkeypatch.setattr(
        config_module, "_FILE_CONFIG_VALUES", copy.deepcopy(config_module.DEFAULT_CONFIG)
    )
    monkeypatch.setattr(config_module, "_FILE_RAW_PROVIDER_KEYS", set(), raising=False)
    Config._update_config_locked({"openharness": {"enabled": True, "max_turns": 15, "max_script_chars": 1200}})
    assert Config.OPENHARNESS_ENABLED is True
    assert Config.OPENHARNESS_MAX_TURNS == 15
    assert Config.OPENHARNESS_MAX_SCRIPT_CHARS == 1200
    assert clean_oh_env["written"]["openharness"]["enabled"] is True
    # 再关闭立即生效
    Config._update_config_locked({"openharness": {"enabled": False}})
    assert Config.OPENHARNESS_ENABLED is False


def _run_start_project(monkeypatch, *, enabled: bool, script_source: str, mode: str, is_admin: bool = False):
    monkeypatch.setattr(Config, "OPENHARNESS_ENABLED", enabled)
    monkeypatch.setattr(Config, "REFERENCE_GENERATION_ENABLED", True)
    captured = {}

    def fake_resolve(file_path, owner_key):
        return f"/tmp/fake_upload/{file_path}"

    def fake_create_session(session_id, meta, owner=None):
        captured["meta"] = copy.deepcopy(meta)
        return {"status": "pending"}

    async def fake_engine_call(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    preflight_modes = []
    real_preflight = workflow_mod._preflight_reference_mode_dependency

    def spy_preflight(stage, values, *args, **kwargs):
        preflight_modes.append(values.get("video_generation_mode"))
        return real_preflight(stage, values, *args, **kwargs)

    monkeypatch.setattr(workflow_mod, "resolve_uploaded_document", fake_resolve)
    monkeypatch.setattr(workflow_mod, "workflow_engine", SimpleNamespace(create_session=fake_create_session))
    monkeypatch.setattr(workflow_mod, "_engine_call", fake_engine_call)
    monkeypatch.setattr(workflow_mod, "_preflight_reference_mode_dependency", spy_preflight)
    monkeypatch.setattr(workflow_mod, "_require_model_fields", lambda values: None)
    monkeypatch.setattr(workflow_mod, "apply_generation_defaults_for_non_admin", lambda values, explicit_fields=None: dict(values))
    monkeypatch.setattr(workflow_mod, "set_session_context", lambda sid: None)

    req = workflow_mod.ProjectStartRequest(
        idea="测试想法",
        script_source=script_source,
        file_path="script.txt" if script_source == "upload" else None,
        video_generation_mode=mode,
        video_dispatch_mode="auto",
        llm_model="llm-1",
        vlm_model="vlm-1",
        image_t2i_model="t2i-1",
    )
    user = CurrentUser(login="alice", owner_key="alice_key", is_admin=is_admin)
    resp = asyncio.run(workflow_mod.start_project(req, user=user))
    return captured["meta"], resp, preflight_modes


@pytest.mark.parametrize(
    "enabled,script_source,req_mode,expected_mode,expected_video_mode",
    [
        (True, "upload", "first_frame", "openharness", "reference"),
        (True, "upload", "start_end_frame", "openharness", "reference"),
        (False, "upload", "first_frame", "native", "first_frame"),
        (True, "idea", "start_end_frame", "native", "start_end_frame"),
        (False, "idea", "first_frame", "native", "first_frame"),
    ],
)
def test_start_project_mode_fixation(monkeypatch, enabled, script_source, req_mode, expected_mode, expected_video_mode):
    meta, resp, preflight_modes = _run_start_project(
        monkeypatch, enabled=enabled, script_source=script_source, mode=req_mode, is_admin=False
    )
    assert meta["storyboard_rewrite_mode"] == expected_mode
    assert meta["video_generation_mode"] == expected_video_mode
    assert resp["params"]["storyboard_rewrite_mode"] == expected_mode
    assert resp["params"]["video_generation_mode"] == expected_video_mode
    # 前置依赖校验照常执行且看到的是实际生效的 video_generation_mode
    assert preflight_modes == [expected_video_mode]


def test_start_project_non_admin_reference_preflight_actually_runs(monkeypatch):
    # 参考图开关开启时 openharness 强制 reference 照常过参考图前置校验不抛错；用户选 first_frame 也会被固定为 reference
    meta, resp, _ = _run_start_project(
        monkeypatch, enabled=True, script_source="upload", mode="first_frame", is_admin=True
    )
    assert meta["video_generation_mode"] == "reference"
    assert resp["params"]["storyboard_rewrite_mode"] == "openharness"


def test_storyboard_rewrite_mode_registered_in_session_meta_keys_and_drop_injected():
    assert "storyboard_rewrite_mode" in SESSION_META_KEYS
    kept = WorkflowEngine._drop_injected_params(
        None,
        {
            "storyboard_rewrite_mode": "openharness",
            "title": "t",
            "episodes": [{"episode_number": 1, "content": "正文"}],
        },
    )
    assert "storyboard_rewrite_mode" not in kept
    assert kept["title"] == "t"


def test_get_config_non_admin_exposes_openharness_enabled_without_secrets(monkeypatch):
    fake_cfg = copy.deepcopy(Config.as_dict())
    fake_cfg["openharness"] = {
        "enabled": True,
        "base_url": "http://openharness:8002",
        "timeout": 600,
        "max_turns": 12,
        "max_concurrency": 2,
        "max_script_chars": 5000,
    }
    fake_cfg["api_providers"] = {"local_llm": {"api_key": "sk-super-secret-value", "base_url": "http://x"}}
    fake_cfg["database"] = {"dsn": "postgresql://user:pass@host/db", "secret_key": "s3cr3t"}
    monkeypatch.setattr(Config, "as_dict", classmethod(lambda cls: copy.deepcopy(fake_cfg)))
    monkeypatch.setattr(Config, "ENV_OVERRIDES", {}, raising=False)

    app = FastAPI()
    app.include_router(config_router.router)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        login="bob", owner_key="bob_key", is_admin=False
    )
    client = TestClient(app)
    resp = client.get("/api/config")
    assert resp.status_code == 200
    body = resp.json()["config"]
    assert body["openharness"]["enabled"] is True
    # 敏感值一律脱敏，不泄露原密钥/DSN/secret
    raw_text = resp.text
    assert "sk-super-secret-value" not in raw_text
    assert "postgresql://user:pass" not in raw_text
    assert "s3cr3t" not in raw_text
    assert body["api_providers"]["local_llm"]["api_key"] == "***"
    assert body["database"]["dsn"] == "***"
