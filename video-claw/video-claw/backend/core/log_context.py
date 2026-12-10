"""日志上下文：为每条日志提供用户 / 会话归属。

仅依赖标准库 contextvars，不引用其他业务模块（供 `api/logging_config.py`
与 `core/identity.py` 双向复用而不形成环）：

- `UserIdentityMiddleware` 在 HTTP 入口按请求设置用户与 URL 中的会话 ID；
- 工作流后台任务（asyncio 子任务、to_thread 线程）继承创建时的上下文；
- 落盘层（`api/logging_config.py`）读取归属，写总日志与按用户/按会话日志。
"""
from __future__ import annotations

import re
from contextvars import ContextVar, Token

_current_user: ContextVar[str] = ContextVar("vc_log_user", default="")
_current_session: ContextVar[str] = ContextVar("vc_log_session", default="")

# 会话 ID 只出现在这些路由前缀下（/api/project/{sid}/... 与 /api/sessions/{sid}）；
# /api/project/start 是固定路由，不是会话 ID。
_SESSION_PATH_RE = re.compile(r"^/api/(?:project|sessions)/(?!start(?:/|$))([^/?#]+)")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_FILENAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_.@-]+")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def set_user_context(login: str) -> Token:
    return _current_user.set(str(login or "").strip())


def reset_user_context(token: Token) -> None:
    try:
        _current_user.reset(token)
    except ValueError:
        # 跨任务 reset 会因上下文不同而失败；退出路径不得因此阻断
        pass


def current_user_login() -> str:
    return _current_user.get()


def set_session_context(session_id: str | None) -> Token:
    return _current_session.set(sanitize_session_id(session_id))


def reset_session_context(token: Token) -> None:
    try:
        _current_session.reset(token)
    except ValueError:
        pass


def current_session_id() -> str:
    return _current_session.get()


def sanitize_session_id(value: object) -> str:
    """会话 ID 白名单校验：不满足字符集/长度的输入直接丢弃。"""
    text = str(value or "").strip()
    return text if _SESSION_ID_RE.fullmatch(text) else ""


def extract_session_id(path: str) -> str:
    """从请求路径提取会话 ID；非会话路由返回空串。"""
    match = _SESSION_PATH_RE.match(str(path or ""))
    if not match:
        return ""
    return sanitize_session_id(match.group(1))


def sanitize_log_component(value: str, fallback: str = "-") -> str:
    """日志文件名安全化：与登录名白名单同源，杜绝目录穿越。"""
    text = _FILENAME_UNSAFE_RE.sub("_", str(value or "").strip())[:64].strip(".")
    if not text or text in {".", ".."}:
        return fallback
    return text


def escape_log_text(value: object, limit: int = 0) -> str:
    """不可信文本转义：换行/回车/ANSI 等控制字符不得伪造整行日志。

    仅用于外部输入（如浏览器上报、上传内容预览）落盘前；后端自身消息
    保持原样（异常栈等保留多行可读性）。转义覆盖 C0/C1 控制字符，
    limit>0 时先转义再截断，保证结果不超过 limit 个字符。
    """
    text = str(value if value is not None else "")
    text = text.replace("\r", "\\r").replace("\n", "\\n")
    text = _CONTROL_RE.sub(lambda match: f"\\x{ord(match.group(0)):02x}", text)
    if limit > 0:
        text = text[:limit]
    return text
