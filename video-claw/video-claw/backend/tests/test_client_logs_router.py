"""浏览器日志上报：注入转义、体积/条数边界、限流、通道分流与显式 session 归属。"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from api import logging_config
from api.routers import client_logs
from config import settings
from core import log_context
from core.identity import UserIdentityMiddleware


def make_request(payload: dict | bytes, host: str = "127.0.0.1", content_length: str | None = None) -> Request:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    headers = [(b"content-type", b"application/json")]
    if content_length is not None:
        headers.append((b"content-length", content_length.encode()))
    delivered = False

    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/client-logs",
        "raw_path": b"/api/client-logs",
        "query_string": b"",
        "headers": headers,
        "client": (host, 12345),
        "server": ("testserver", 80),
    }
    return Request(scope, receive)


def _restore_root(snapshot):
    root = logging.getLogger()
    root.handlers[:] = snapshot[0]
    root.setLevel(snapshot[1])


@pytest.fixture(autouse=True)
def _reset_rate_buckets():
    client_logs._rate_buckets.clear()
    yield
    client_logs._rate_buckets.clear()


def test_ingest_client_logs_writes_frontend_and_context_files(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_config, "_listener", None)
    monkeypatch.setenv("VC_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("VC_LOG_FILES", raising=False)
    root = logging.getLogger()
    snapshot = (list(root.handlers), root.level)
    request = make_request(
        {
            "entries": [
                {
                    "level": "error",
                    "event": "js_error",
                    "message": "boom",
                    "url": "/space?session=1793",
                    "session_id": "1793",
                },
                {
                    "level": "weird-level",
                    "event": "page_view",
                    "message": "viewed",
                    "session_id": "bad/../id",
                },
            ]
        }
    )
    try:
        logging_config.setup_concurrent_logging()
        user_token = log_context.set_user_context("alice")
        try:
            result = asyncio.run(client_logs.ingest_client_logs(request))
        finally:
            log_context.reset_user_context(user_token)
    finally:
        logging_config.stop_concurrent_logging()
        _restore_root(snapshot)
        logging_config._listener = None

    assert result == {"accepted": 2}
    frontend_text = (tmp_path / "frontend" / f"frontend-{logging_config._RUN_STAMP}.log").read_text(encoding="utf-8")
    backend_text = (tmp_path / "backend" / f"backend-{logging_config._RUN_STAMP}.log").read_text(encoding="utf-8")
    user_text = (tmp_path / "users" / f"alice-{logging_config._RUN_STAMP}.log").read_text(encoding="utf-8")
    session_text = (tmp_path / "sessions" / f"1793-{logging_config._RUN_STAMP}.log").read_text(encoding="utf-8")

    assert "[js_error] boom" in frontend_text
    assert "[page_view] viewed" in frontend_text
    assert "boom" not in backend_text
    assert "boom" in user_text and "boom" in session_text
    # 非法 session 被白名单拒绝：不产生对应文件，仅进总前端日志与用户日志
    assert "viewed" in user_text
    assert not (tmp_path / "sessions" / "bad_.._id.log").exists()


def test_ingest_client_logs_escapes_multiline_and_ansi_injection(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_config, "_listener", None)
    monkeypatch.setenv("VC_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("VC_LOG_FILES", raising=False)
    root = logging.getLogger()
    snapshot = (list(root.handlers), root.level)
    payload = {
        "entries": [
            {
                "level": "error",
                "event": "js_error",
                "message": "x\n2026-12-10 | i INFO | user=victim | session=1 | forged\n\x1b[2Jclear",
                "url": "/space?session=1",
                "session_id": "1793",
            }
        ]
    }
    try:
        logging_config.setup_concurrent_logging()
        user_token = log_context.set_user_context("alice")
        try:
            result = asyncio.run(client_logs.ingest_client_logs(make_request(payload)))
        finally:
            log_context.reset_user_context(user_token)
    finally:
        logging_config.stop_concurrent_logging()
        _restore_root(snapshot)
        logging_config._listener = None

    assert result == {"accepted": 1}
    frontend_lines = (tmp_path / "frontend" / f"frontend-{logging_config._RUN_STAMP}.log").read_text(encoding="utf-8").splitlines()
    injected = [line for line in frontend_lines if "forged" in line]
    assert len(injected) == 1
    # 换行与 ANSI 必须转义成可见字符，且伪造内容不能顶替行首的真实归属列
    assert "\\n" in injected[0] and "\\x1b" in injected[0]
    assert "user=alice" in injected[0]
    assert injected[0].startswith("20")  # 行首仍是时间戳，而非伪造内容


def test_ingest_client_logs_rejects_oversize_body(monkeypatch):
    payload = {"entries": [{"level": "info", "event": "e", "message": "m" * 1000}]}
    big = json.dumps(payload).encode() * 400  # 远超 256KB
    with pytest.raises(HTTPException) as exc:
        asyncio.run(client_logs.ingest_client_logs(make_request(big)))
    assert exc.value.status_code == 413

    # Content-Length 声明超限时在读取前即拒绝
    with pytest.raises(HTTPException) as exc2:
        asyncio.run(
            client_logs.ingest_client_logs(
                make_request(b"{}", content_length=str(client_logs.MAX_BODY_BYTES + 1))
            )
        )
    assert exc2.value.status_code == 413


def test_ingest_client_logs_rejects_too_many_entries(monkeypatch):
    entries = [{"level": "info", "event": "e", "message": "m"} for _ in range(client_logs.MAX_ENTRIES + 1)]
    with pytest.raises(HTTPException) as exc:
        asyncio.run(client_logs.ingest_client_logs(make_request({"entries": entries})))
    assert exc.value.status_code == 422


def test_ingest_client_logs_rate_limit(monkeypatch):
    monkeypatch.setattr(client_logs, "RATE_MAX_REQUESTS_USER", 2)
    user_token = log_context.set_user_context("alice")
    try:
        payload = {"entries": [{"level": "info", "event": "e", "message": "m"}]}
        assert asyncio.run(client_logs.ingest_client_logs(make_request(payload))) == {"accepted": 1}
        assert asyncio.run(client_logs.ingest_client_logs(make_request(payload))) == {"accepted": 1}
        with pytest.raises(HTTPException) as exc:
            asyncio.run(client_logs.ingest_client_logs(make_request(payload)))
        assert exc.value.status_code == 429
    finally:
        log_context.reset_user_context(user_token)


def test_rotating_logins_still_limited_by_ip(monkeypatch):
    """默认空 CIDR 全信任身份头：轮换 login 换桶也必须被 IP 桶拦住。"""
    monkeypatch.setattr(settings, "USERS_TRUSTED_PROXY_CIDRS", "")
    monkeypatch.setattr(client_logs, "RATE_MAX_REQUESTS_IP", 3)
    request = make_request({"entries": []}, host="10.9.9.9")
    decisions = []
    for login in ("a", "b", "c", "d"):
        token = log_context.set_user_context(login)
        try:
            decisions.append(client_logs._rate_limited(request))
        finally:
            log_context.reset_user_context(token)
    assert decisions == [False, False, False, True]


def test_rate_window_resets_and_keys_are_separate():
    now = time.monotonic()
    assert client_logs._consume_rate_token("user:a", 240, now) is True
    assert client_logs._consume_rate_token("user:a", 240, now) is True
    assert client_logs._consume_rate_token("user:b", 240, now) is True
    later = now + client_logs.RATE_WINDOW_SECONDS + 1
    assert client_logs._consume_rate_token("user:a", 240, later) is True


def test_rate_bucket_overflow_evicts_oldest_without_clearing(monkeypatch):
    monkeypatch.setattr(client_logs, "RATE_MAX_KEYS", 2)
    now = time.monotonic()
    assert client_logs._consume_rate_token("u1", 100, now) is True
    assert client_logs._consume_rate_token("u2", 100, now) is True
    assert client_logs._consume_rate_token("u3", 100, now) is True
    # 只淘汰最旧 key，不清空全表；u2 的计数必须保留
    assert set(client_logs._rate_buckets) == {"u2", "u3"}
    assert client_logs._consume_rate_token("u2", 1, now) is False


def test_ingest_client_logs_limits_message_length(monkeypatch):
    captured = []

    class Capture(logging.Handler):
        def emit(self, record):
            captured.append(record.getMessage())

    probe = logging.getLogger("frontend.client")
    handler = Capture()
    old_propagate = probe.propagate
    old_level = probe.level
    probe.addHandler(handler)
    probe.propagate = False
    probe.setLevel(logging.DEBUG)
    try:
        payload = {"entries": [{"level": "info", "event": "e", "message": "m" * 5000}]}
        result = asyncio.run(client_logs.ingest_client_logs(make_request(payload)))
    finally:
        probe.removeHandler(handler)
        probe.propagate = old_propagate
        probe.setLevel(old_level)

    assert result == {"accepted": 1}
    assert len(captured) == 1
    assert "m" * client_logs.MAX_MESSAGE in captured[0]
    assert "m" * (client_logs.MAX_MESSAGE + 1) not in captured[0]


def test_identity_middleware_log_user_requires_trusted_source(monkeypatch):
    monkeypatch.setattr(settings, "USERS_MODE", "guip")
    monkeypatch.setattr(settings, "USERS_TRUSTED_PROXY_CIDRS", "127.0.0.1/32")
    seen = {}

    async def inner_app(scope, receive, send):
        seen["user"] = log_context.current_user_login()

    async def receive():
        return {"type": "http.request"}

    async def send(_message):
        return None

    middleware = UserIdentityMiddleware(inner_app)
    base_scope = {
        "type": "http",
        "path": "/api/client-logs",
        "headers": [(b"x-user-login-name", b"alice")],
        "state": {},
    }
    asyncio.run(middleware({**base_scope, "client": ("10.0.0.9", 1234)}, receive, send))
    assert seen["user"] == "anonymous"
    asyncio.run(middleware({**base_scope, "client": ("127.0.0.1", 1234)}, receive, send))
    assert seen["user"] == "alice"
