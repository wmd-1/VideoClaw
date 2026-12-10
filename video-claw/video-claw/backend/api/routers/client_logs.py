"""浏览器端日志上报：落盘到总前端日志与按用户/按会话日志。

前端 `lib/clientLogger.ts` 批量 POST 本接口。不做登录鉴权（日志链路
best-effort），但有防滥用边界：

- 请求体流式限长（超限 413），条数由模型层封顶（超限 422）；
- 按用户（经可信来源校验后的归属）或客户端 IP 做固定窗口限流（超限 429）；
  IP 维度始终生效（即使默认信任声明式身份头，轮换登录名也受 IP 制约）；
- 所有不可信文本（message/event/url/ts）先转义换行/控制字符再落盘，
  不能通过换行伪造整行日志；
- 署名归属由 `UserIdentityMiddleware` 的 contextvars 决定，不信任来源
  （USERS_TRUSTED_PROXY_CIDRS 配置下）只归 anonymous。

注意：与项目既有身份模型一致，`X-User-Login-Name` 是声明式归属而非认证；
默认未配置 trusted_proxy_cidrs 时应在可信内网内部暴露本服务。
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from core.log_context import (
    current_user_login,
    escape_log_text,
    sanitize_session_id,
)

router = APIRouter(tags=["Logs"])

# 与 api/logging_config.py 的通道判定同源：该命名空间写入 frontend/frontend.log
logger = logging.getLogger("frontend.client")

MAX_ENTRIES = 50
MAX_MESSAGE = 2000
MAX_URL = 500
MAX_EVENT = 80
MAX_TS = 40
MAX_BODY_BYTES = 256 * 1024

# 固定窗口限流：IP 维度始终生效（防轮换登录名换桶），可信登录名再叠一层。
RATE_WINDOW_SECONDS = 60.0
RATE_MAX_REQUESTS_USER = 240
RATE_MAX_REQUESTS_IP = 1200
# 限流桶数量上限：超限按最旧淘汰（不清空全表，避免帮攻击者重置所有桶）
RATE_MAX_KEYS = 4096

_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warn": logging.WARNING,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}

_rate_lock = threading.Lock()
_rate_buckets: "OrderedDict[str, tuple[float, int]]" = OrderedDict()


class ClientLogEntry(BaseModel):
    ts: str = ""
    level: str = "info"
    event: str = ""
    message: str = ""
    url: str = ""
    session_id: Optional[str] = None


class ClientLogBatch(BaseModel):
    entries: List[ClientLogEntry] = Field(default_factory=list, max_length=MAX_ENTRIES)


def _consume_rate_token(key: str, limit: int, now: float | None = None) -> bool:
    """固定窗口限流；返回 False 表示超限。桶数量有上限，超限淘汰最旧 key。"""
    moment = time.monotonic() if now is None else now
    with _rate_lock:
        window_start, count = _rate_buckets.get(key, (moment, 0))
        if moment - window_start >= RATE_WINDOW_SECONDS:
            window_start, count = moment, 0
        count += 1
        _rate_buckets[key] = (window_start, count)
        _rate_buckets.move_to_end(key)
        while len(_rate_buckets) > RATE_MAX_KEYS:
            _rate_buckets.popitem(last=False)
        return count <= limit


def _client_host(request: Request) -> str:
    client = getattr(request, "client", None)
    return str(getattr(client, "host", "") or "unknown")


def _rate_limited(request: Request) -> bool:
    """IP 桶始终生效；可信登录名（中间件归属非 anonymous）再叠用户桶。"""
    if not _consume_rate_token(f"ip:{_client_host(request)}", RATE_MAX_REQUESTS_IP):
        return True
    login = current_user_login()
    if login and login not in {"anonymous", "system"}:
        if not _consume_rate_token(f"user:{login}", RATE_MAX_REQUESTS_USER):
            return True
    return False


def _rate_key(request: Request) -> str:
    """请求主限流 key（保留供日志/测试路径使用）。"""
    login = current_user_login()
    if login and login not in {"anonymous", "system"}:
        return f"user:{login}"
    return f"ip:{_client_host(request)}"


async def _read_body_limited(request: Request, limit: int) -> bytes:
    """流式读取请求体并在超限时立即中止（不把超大 body 全部读进内存）。"""
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > limit:
                raise HTTPException(status_code=413, detail="日志上报体过大")
        except ValueError:
            pass
    chunks: List[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail="日志上报体过大")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/api/client-logs", status_code=202)
async def ingest_client_logs(request: Request) -> dict:
    if _rate_limited(request):
        raise HTTPException(status_code=429, detail="日志上报过于频繁")
    body = await _read_body_limited(request, MAX_BODY_BYTES)
    if not body:
        return {"accepted": 0}
    try:
        batch = ClientLogBatch.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="日志负载格式不合法") from exc

    accepted = 0
    for entry in batch.entries:
        # 外部输入统一转义后再落盘：换行/ANSI 不得伪造整行或污染终端
        message = escape_log_text(entry.message, MAX_MESSAGE).strip()
        event = escape_log_text(entry.event, MAX_EVENT).strip() or "-"
        if not message and event == "-":
            continue
        level = _LEVELS.get(str(entry.level or "info").strip().lower(), logging.INFO)
        url = escape_log_text(entry.url, MAX_URL).strip()
        ts = escape_log_text(entry.ts, MAX_TS).strip()
        extra = None
        session_id = sanitize_session_id(entry.session_id)
        if session_id:
            # 显式 session 优先于请求路径上下文：上报请求自身路径不含会话 ID
            extra = {"session_id": session_id}
        logger.log(level, "[%s] %s | url=%s | ts=%s", event, message, url, ts, extra=extra)
        accepted += 1
    return {"accepted": accepted}
