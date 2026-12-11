"""日志归属：路径提取、文件名安全化、过滤器注入、按用户/会话落盘与通道分流。"""
from __future__ import annotations

import asyncio
import logging
import re

from api import logging_config
from config import settings
from core import log_context
from core.identity import UserIdentityMiddleware


def test_run_stamp_default_has_millis(monkeypatch):
    monkeypatch.delenv("VC_LOG_RUN_STAMP", raising=False)
    stamp = logging_config._resolve_run_stamp()
    # 含毫秒：避免同秒重启复用同一日志文件
    assert re.fullmatch(r"\d{8}-\d{6}\d{3}", stamp)


def test_run_stamp_env_is_sanitized(monkeypatch):
    monkeypatch.setenv("VC_LOG_RUN_STAMP", "../evil stamp")
    stamp = logging_config._resolve_run_stamp()
    assert stamp and "/" not in stamp and stamp not in {".", ".."}


def test_extract_session_id_from_paths():
    assert log_context.extract_session_id("/api/project/1793926098828/status") == "1793926098828"
    assert log_context.extract_session_id("/api/sessions/abc-DEF_1") == "abc-DEF_1"
    # 固定路由不是会话 ID；非会话路由返回空
    assert log_context.extract_session_id("/api/project/start") == ""
    assert log_context.extract_session_id("/api/sessions") == ""
    assert log_context.extract_session_id("/api/models/availability") == ""
    # 白名单拒绝非法字符：提取只取首段，非法首段直接丢弃
    assert log_context.extract_session_id("/api/project/1/../2") == "1"
    assert log_context.extract_session_id("/api/project/%2e%2e%2fevil/status") == ""


def test_sanitize_log_component_blocks_traversal():
    safe = log_context.sanitize_log_component("../../etc/passwd")
    assert "/" not in safe and safe not in {"", ".", ".."}
    assert log_context.sanitize_log_component("alice@corp") == "alice@corp"
    assert log_context.sanitize_log_component("") == "-"


def test_escape_log_text_neutralizes_injection():
    escaped = log_context.escape_log_text("a\nb\r\x1b[31mred")
    assert "\n" not in escaped and "\r" not in escaped and "\x1b" not in escaped
    assert "\\n" in escaped and "\\r" in escaped and "\\x1b" in escaped
    # C1 控制字符（0x80-0x9f）同样转义
    assert log_context.escape_log_text("\x9b1") == "\\x9b1"
    # limit 语义：先转义后截断，结果不超过 limit 个字符
    assert log_context.escape_log_text("x" * 10, limit=4) == "xxxx"
    assert log_context.escape_log_text("a\nb", limit=3) == "a\\n"
    assert log_context.escape_log_text(None) == ""


def test_context_file_handler_long_login_names_do_not_collide(tmp_path):
    handler = logging_config.ContextFileHandler(tmp_path, max_bytes=1_000_000)
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        for index, suffix in enumerate(("a" * 80 + "-one", "a" * 80 + "-two")):
            record = logging.makeLogRecord(
                {"name": "core.test", "levelname": "INFO", "levelno": logging.INFO, "msg": f"m{index}"}
            )
            record.user_login = suffix
            record.session_id = "-"
            handler.handle(record)
    finally:
        handler.close()
    files = sorted((tmp_path / "users").glob("*.log"))
    assert len(files) == 2
    assert {f.read_text(encoding="utf-8").strip().splitlines()[-1] for f in files} == {"m0", "m1"}


def test_context_file_handler_normalized_names_do_not_collide(tmp_path):
    """短值规范化后碰撞（a/b vs a_b）也靠哈希区分。"""
    handler = logging_config.ContextFileHandler(tmp_path, max_bytes=1_000_000)
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        for index, login in enumerate(("a/b", "a_b")):
            record = logging.makeLogRecord(
                {"name": "core.test", "levelname": "INFO", "levelno": logging.INFO, "msg": f"n{index}"}
            )
            record.user_login = login
            record.session_id = "-"
            handler.handle(record)
    finally:
        handler.close()
    files = sorted((tmp_path / "users").glob("*.log"))
    assert len(files) == 2
    assert {f.read_text(encoding="utf-8").strip() for f in files} == {"n0", "n1"}


def test_log_context_filter_injects_defaults_and_respects_extra():
    filter_ = logging_config.LogContextFilter()

    record = logging.makeLogRecord({"name": "core.agent"})
    assert filter_.filter(record) is True
    assert record.user_login == "system"
    assert record.session_id == "-"
    assert record.channel == "backend"

    record = logging.makeLogRecord({"name": "frontend.client"})
    record.user_login = "alice"
    record.session_id = "1793"
    filter_.filter(record)
    assert record.user_login == "alice"
    assert record.session_id == "1793"
    assert record.channel == "frontend"


def test_context_file_handler_writes_user_and_session_files(tmp_path):
    handler = logging_config.ContextFileHandler(tmp_path, max_bytes=1_000_000)
    handler.setFormatter(logging.Formatter("%(levelname)s|%(name)s|%(message)s"))
    try:
        record = logging.makeLogRecord(
            {"name": "core.test", "levelname": "INFO", "levelno": logging.INFO, "msg": "hello"}
        )
        record.user_login = "alice"
        record.session_id = "1793"
        handler.handle(record)

        startup = logging.makeLogRecord(
            {"name": "core.test", "levelname": "INFO", "levelno": logging.INFO, "msg": "startup"}
        )
        startup.user_login = "system"
        startup.session_id = "-"
        handler.handle(startup)
    finally:
        handler.close()

    assert "hello" in (tmp_path / "users" / "alice.log").read_text(encoding="utf-8")
    assert "hello" in (tmp_path / "sessions" / "1793.log").read_text(encoding="utf-8")
    assert "startup" not in (tmp_path / "users" / "alice.log").read_text(encoding="utf-8")
    assert not (tmp_path / "users" / "system.log").exists()


def test_context_file_handler_rotates(tmp_path):
    handler = logging_config.ContextFileHandler(tmp_path, max_bytes=120, backup_count=2)
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        record = logging.makeLogRecord({"name": "core.test", "levelname": "INFO", "levelno": logging.INFO})
        record.user_login = "alice"
        record.session_id = "-"
        for index in range(12):
            record.msg = f"line-{index:02d}-" + "x" * 20
            handler.handle(record)
    finally:
        handler.close()
    log_file = tmp_path / "users" / "alice.log"
    assert log_file.exists()
    assert (tmp_path / "users" / "alice.log.1").exists()
    assert log_file.stat().st_size <= 120 + 64


def _snapshot_root():
    root = logging.getLogger()
    return list(root.handlers), root.level


def _restore_root(snapshot):
    root = logging.getLogger()
    root.handlers[:] = snapshot[0]
    root.setLevel(snapshot[1])


def test_setup_concurrent_logging_splits_channels_and_context(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_config, "_listener", None)
    monkeypatch.setenv("VC_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("VC_LOG_FILES", raising=False)
    snapshot = _snapshot_root()
    try:
        logging_config.setup_concurrent_logging()
        user_token = log_context.set_user_context("alice")
        session_token = log_context.set_session_context("1793926098828")
        try:
            logging.getLogger("core.demo").info("backend-entry")
            logging.getLogger("frontend.client").warning("frontend-entry")
        finally:
            log_context.reset_user_context(user_token)
            log_context.reset_session_context(session_token)
        logging.getLogger("core.demo").warning("no-context-entry")
    finally:
        logging_config.stop_concurrent_logging()
        _restore_root(snapshot)
        logging_config._listener = None

    backend_text = (tmp_path / "backend" / f"backend-{logging_config._RUN_STAMP}.log").read_text(encoding="utf-8")
    frontend_text = (tmp_path / "frontend" / f"frontend-{logging_config._RUN_STAMP}.log").read_text(encoding="utf-8")
    user_text = (tmp_path / "users" / f"alice-{logging_config._RUN_STAMP}.log").read_text(encoding="utf-8")
    session_text = (tmp_path / "sessions" / f"1793926098828-{logging_config._RUN_STAMP}.log").read_text(encoding="utf-8")

    assert "backend-entry" in backend_text and "frontend-entry" not in backend_text
    assert "frontend-entry" in frontend_text and "backend-entry" not in frontend_text
    assert "backend-entry" in user_text and "frontend-entry" in user_text
    assert "backend-entry" in session_text and "frontend-entry" in session_text
    assert "no-context-entry" in backend_text
    assert "no-context-entry" not in user_text
    assert "user=alice" in user_text and "session=1793926098828" in user_text
    # 通道列（%-8s）：frontend 总日志只收前端通道，backend 总日志只收后端通道
    assert "| frontend " in frontend_text
    assert "| backend  " in backend_text


def test_identity_middleware_sets_and_restores_log_context(monkeypatch):
    # conftest 会在 settings 实例上固定 USERS_MODE；这里 monkeypatch 实例属性
    monkeypatch.setattr(settings, "USERS_MODE", "guip")
    seen = {}

    async def inner_app(scope, receive, send):
        seen["user"] = log_context.current_user_login()
        seen["session"] = log_context.current_session_id()

    async def receive():
        return {"type": "http.request"}

    async def send(_message):
        return None

    middleware = UserIdentityMiddleware(inner_app)
    scope = {
        "type": "http",
        "path": "/api/project/1793/status",
        "headers": [(b"x-user-login-name", b"alice")],
        "state": {},
    }
    asyncio.run(middleware(scope, receive, send))
    assert seen == {"user": "alice", "session": "1793"}

    # 非法登录名：日志归属降级为 anonymous，且不影响路由鉴权路径
    seen.clear()
    scope = {
        "type": "http",
        "path": "/api/project/start",
        "headers": [(b"x-user-login-name", b"../evil")],
        "state": {},
    }
    asyncio.run(middleware(scope, receive, send))
    assert seen == {"user": "anonymous", "session": ""}

    # single 模式固定 local
    monkeypatch.setattr(settings, "USERS_MODE", "single")
    seen.clear()
    scope = {"type": "http", "path": "/api/health", "headers": [], "state": {}}
    asyncio.run(middleware(scope, receive, send))
    assert seen == {"user": "local", "session": ""}
