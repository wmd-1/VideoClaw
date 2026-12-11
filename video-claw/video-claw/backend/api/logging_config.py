"""并发安全日志：stdout + 本地文件（总日志 / 按用户 / 按会话）。

落盘目录由 `VC_LOG_DIR` 指定（容器内默认 /app/logs，宿主机经 compose 挂载
`./data/logs:/app/logs`）；`VC_LOG_FILES=0` 可关闭文件输出（仅 stdout）。
目录不可创建时自动退回仅 stdout，不影响主流程。

文件布局（`<stamp>` 为本次部署后缀，默认进程启动本地时间
`YYYYmmdd-HHMMSSmmm`（含毫秒），可用 `VC_LOG_RUN_STAMP` 覆盖；每次
重新部署生成新文件，旧部署日志保留）：
- backend/backend-<stamp>.log   后端总日志（轮转 50MB × 5）
- frontend/frontend-<stamp>.log 浏览器上报日志（经 /api/client-logs 写入，轮转 50MB × 5）
- users/<login>-<stamp>.log     按用户（后端 + 前端，轮转 20MB × 3）
- sessions/<sid>-<stamp>.log    按会话（轮转 20MB × 3）

前端 Next.js 服务端自身 stdout/stderr 的落盘由容器入口包装脚本完成
（scripts/frontend-log-runner.cjs -> frontend/server-<stamp>.log），不经过本模块。
"""
import atexit
import hashlib
import logging
import os
import queue
import sys
import threading
import time
from collections import OrderedDict
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path
from typing import Dict, Tuple

from config import Config
from core.log_context import (
    current_session_id,
    current_user_login,
    sanitize_log_component,
)

_listener = None
_queue_handler = None
_atexit_registered = False


def _resolve_run_stamp() -> str:
    """本次部署（进程启动）的日志文件名后缀。

    VC_LOG_RUN_STAMP 可显式指定（测试/运维，白名单清洗并截断）；否则取
    进程启动时的本地时间 `YYYYmmdd-HHMMSSmmm`（含毫秒，避免同秒重启
    复用同名文件）。同一进程内不变，每次重新部署生成新后缀。
    """
    raw = str(os.environ.get("VC_LOG_RUN_STAMP", "")).strip()
    if raw:
        return sanitize_log_component(raw, "run")
    now = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    return f"{stamp}{int(now * 1000) % 1000:03d}"


_RUN_STAMP = _resolve_run_stamp()

_CONSOLE_FORMAT = "%(asctime)s | %(level_icon)s %(levelname)-7s | %(name)s:%(lineno)d | %(message)s"
_FILE_FORMAT = (
    "%(asctime)s | %(level_icon)s %(levelname)-7s | %(channel)-8s"
    " | user=%(user_login)s | session=%(session_id)s | %(name)s:%(lineno)d | %(message)s"
)

_FILE_MAX_BYTES = 50 * 1024 * 1024
_FILE_BACKUPS = 5
_CONTEXT_FILE_MAX_BYTES = 20 * 1024 * 1024
_CONTEXT_FILE_BACKUPS = 3
_CONTEXT_MAX_OPEN_FILES = 256

# 浏览器端日志统一走该命名空间（/api/client-logs 消费），用于区分日志通道
FRONTEND_LOGGER_PREFIX = "frontend"


def apply_access_log_setting():
    """Apply the runtime access-log switch for uvicorn request logs."""
    logging.getLogger("uvicorn.access").disabled = not Config.ACCESS_LOG


def _managed_log_level() -> int:
    level_name = str(getattr(Config, "LOG_LEVEL", "INFO") or "INFO").upper()
    return getattr(logging, level_name, logging.INFO)


def apply_log_level_setting():
    """Apply the runtime log-level setting to the queue logger and known noisy loggers."""
    level = _managed_log_level()
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    for handler in root_logger.handlers:
        handler.setLevel(level)
    if _listener is not None:
        for handler in getattr(_listener, "handlers", []) or []:
            handler.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.WARNING if name in {"httpx", "httpcore"} else level)


class AIGCFormatter(logging.Formatter):
    """Custom log formatter that adds level icons for better readability."""

    LEVEL_ICONS = {
        "DEBUG": ".",
        "INFO": "i",
        "WARNING": "!",
        "ERROR": "x",
        "CRITICAL": "X",
    }

    LEVEL_COLORS = {
        "DEBUG": "\033[90m",
        "INFO": "\033[36m",
        "WARNING": "\033[33m",
        "ERROR": "\033[31m",
        "CRITICAL": "\033[1;37;41m",
    }
    RESET = "\033[0m"

    def __init__(self, *args, use_color=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        record.level_icon = self.LEVEL_ICONS.get(record.levelname, record.levelname[:1])
        original_levelname = record.levelname
        if self.use_color:
            color = self.LEVEL_COLORS.get(record.levelname)
            if color:
                record.level_icon = f"{color}{record.level_icon}{self.RESET}"
                record.levelname = f"{color}{record.levelname}{self.RESET}"
        try:
            return super().format(record)
        finally:
            # 多条 handler 共享同一条 record：着色后的 levelname 不得泄漏给其他 handler
            record.levelname = original_levelname


class LogContextFilter(logging.Filter):
    """把 contextvars 中的用户/会话归属注入 record；显式 extra 优先。

    必须挂在 QueueHandler（生产线程）上：QueueListener 的 handler 在监听
    线程执行，那里的 contextvars 与请求无关。监听侧再挂一份作为手工挂载
    handler 场景的兜底（已有属性不会被覆盖）。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "user_login", None):
            record.user_login = current_user_login() or "system"
        if not getattr(record, "session_id", None):
            record.session_id = current_session_id() or "-"
        if not getattr(record, "channel", None):
            top = str(record.name or "").split(".", 1)[0]
            record.channel = "frontend" if top == FRONTEND_LOGGER_PREFIX else "backend"
        return True


class ChannelFilter(logging.Filter):
    """按日志通道过滤（backend / frontend），保证两份总日志互不混入。"""

    def __init__(self, channel: str):
        super().__init__()
        self._channel = channel

    def filter(self, record: logging.LogRecord) -> bool:
        return getattr(record, "channel", "") == self._channel


class ContextFileHandler(logging.Handler):
    """按归属追加写 users/<user>.log 与 sessions/<sid>.log。

    由 QueueListener 单线程驱动，但 handler 也可能被独立挂载，故内部加锁。
    打开的文件句柄做 LRU 淘汰（超过上限关闭最久未用的）；单文件按大小
    轮转（.1/.2/...），避免长时间运行后无限膨胀。stamp 为本次部署标识，
    非空时附在文件名尾部（users/alice-<stamp>.log），区分每次重新部署。
    """

    def __init__(
        self,
        base_dir: Path,
        *,
        stamp: str = "",
        max_bytes: int = _CONTEXT_FILE_MAX_BYTES,
        backup_count: int = _CONTEXT_FILE_BACKUPS,
        max_open_files: int = _CONTEXT_MAX_OPEN_FILES,
    ):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.stamp = sanitize_log_component(stamp, "") if stamp else ""
        self.max_bytes = max_bytes
        self.backup_count = backup_count
        self.max_open_files = max_open_files
        self._files: "OrderedDict[Path, Tuple[object, int]]" = OrderedDict()
        self._lock = threading.Lock()

    def _suffix(self) -> str:
        return f"-{self.stamp}" if self.stamp else ""

    def _open(self, path: Path) -> Tuple[object, int]:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = open(path, "ab")
        size = os.fstat(stream.fileno()).st_size
        if len(self._files) >= self.max_open_files:
            _, (old_stream, _) = self._files.popitem(last=False)
            try:
                old_stream.close()
            except OSError:
                pass
        opened = (stream, size)
        self._files[path] = opened
        return opened

    def _rotate(self, path: Path) -> None:
        for index in range(self.backup_count - 1, 0, -1):
            source = path.with_name(f"{path.name}.{index}")
            target = path.with_name(f"{path.name}.{index + 1}")
            if source.exists():
                os.replace(source, target)
        if path.exists():
            os.replace(path, path.with_name(f"{path.name}.1"))

    def _write(self, path: Path, line: str) -> None:
        data = line.encode("utf-8", "replace")
        with self._lock:
            if path in self._files:
                stream, size = self._files[path]
                if size and size + len(data) > self.max_bytes:
                    try:
                        stream.close()
                    except OSError:
                        pass
                    self._files.pop(path, None)
                    self._rotate(path)
                    stream, size = self._open(path)
            else:
                stream, size = self._open(path)
            stream.write(data)
            stream.flush()
            self._files[path] = (stream, size + len(data))
            self._files.move_to_end(path)

    def _component(self, raw: object, limit: int = 64) -> str:
        """文件名分量：安全字符 + 短哈希（12 位）。

        超长或规范化发生改动时附哈希，避免不同原件截断/替换后碰撞。
        """
        value = str(raw or "").strip()
        safe = sanitize_log_component(value, "")
        if not safe:
            return ""
        if len(value) > limit or safe != value:
            digest = hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]
            return f"{safe[:limit - 13]}-{digest}"
        return safe

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record) + "\n"
            user = self._component(getattr(record, "user_login", ""))
            session = self._component(getattr(record, "session_id", ""))
            suffix = self._suffix()
            # 无请求归属(startup/cron)只进总日志，不落 system 假用户文件
            if user and user != "system":
                self._write(self.base_dir / "users" / f"{user}{suffix}.log", line)
            if session and session != "-":
                self._write(self.base_dir / "sessions" / f"{session}{suffix}.log", line)
        except Exception:  # noqa: BLE001 - 日志落盘失败不得影响业务
            self.handleError(record)

    def close(self) -> None:
        with self._lock:
            for stream, _ in self._files.values():
                try:
                    stream.close()
                except OSError:
                    pass
            self._files.clear()
        super().close()


def _files_enabled() -> bool:
    raw = str(os.environ.get("VC_LOG_FILES", "")).strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _resolve_log_dir():
    """解析日志根目录；不可创建时返回 None（退回仅 stdout）。"""
    if not _files_enabled():
        return None
    raw = str(os.environ.get("VC_LOG_DIR", "")).strip()
    candidate = Path(raw) if raw else Path("/app/logs")
    try:
        candidate.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return candidate


def _build_file_handlers(log_dir: Path, level: int):
    formatter = AIGCFormatter(_FILE_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")
    context_filter = LogContextFilter()
    handlers = []
    stamp = _RUN_STAMP

    backend_path = log_dir / "backend" / f"backend-{stamp}.log"
    backend_path.parent.mkdir(parents=True, exist_ok=True)
    backend_handler = RotatingFileHandler(
        backend_path, maxBytes=_FILE_MAX_BYTES, backupCount=_FILE_BACKUPS, encoding="utf-8"
    )
    backend_handler.setLevel(level)
    backend_handler.setFormatter(formatter)
    backend_handler.addFilter(context_filter)
    backend_handler.addFilter(ChannelFilter("backend"))
    handlers.append(backend_handler)

    frontend_path = log_dir / "frontend" / f"frontend-{stamp}.log"
    frontend_path.parent.mkdir(parents=True, exist_ok=True)
    frontend_handler = RotatingFileHandler(
        frontend_path, maxBytes=_FILE_MAX_BYTES, backupCount=_FILE_BACKUPS, encoding="utf-8"
    )
    frontend_handler.setLevel(level)
    frontend_handler.setFormatter(formatter)
    frontend_handler.addFilter(context_filter)
    frontend_handler.addFilter(ChannelFilter("frontend"))
    handlers.append(frontend_handler)

    context_handler = ContextFileHandler(log_dir, stamp=stamp)
    context_handler.setLevel(level)
    context_handler.setFormatter(formatter)
    context_handler.addFilter(context_filter)
    handlers.append(context_handler)
    return handlers


def stop_concurrent_logging() -> None:
    """Stop the queue listener after flushing pending records; safe to call repeatedly."""
    global _listener, _queue_handler
    listener, _listener = _listener, None
    handler, _queue_handler = _queue_handler, None
    if handler is not None:
        # 先摘掉入队口，避免停止后继续向无消费者的无界队列投递（内存泄漏）
        try:
            logging.getLogger().removeHandler(handler)
        except Exception:  # noqa: BLE001 - 移除失败不得阻断退出
            pass
        try:
            handler.close()
        except Exception:  # noqa: BLE001
            pass
    if listener is None:
        return
    try:
        listener.stop()
    except Exception:  # noqa: BLE001 - 退出路径不得因日志收尾阻断进程
        pass
    for item in getattr(listener, "handlers", []) or []:
        try:
            item.close()
        except Exception:  # noqa: BLE001 - 关闭失败不得阻断退出
            pass


def setup_concurrent_logging():
    """Configure queue-based logging so worker threads do not interleave output."""
    global _listener, _queue_handler, _atexit_registered
    if _listener is not None:
        return _listener

    level = _managed_log_level()

    log_queue = queue.Queue(-1)
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(level)
    console_handler.setFormatter(AIGCFormatter(
        _CONSOLE_FORMAT,
        datefmt="%H:%M:%S",
        use_color=sys.stdout.isatty(),
    ))

    handlers = [console_handler]
    log_dir = _resolve_log_dir()
    if log_dir is not None:
        try:
            handlers.extend(_build_file_handlers(log_dir, level))
        except OSError as exc:
            print(f"file logging disabled: {exc}", file=sys.stderr)
            log_dir = None

    listener = QueueListener(log_queue, *handlers, respect_handler_level=True)
    listener.start()

    queue_handler = QueueHandler(log_queue)
    # 归属必须在入队前（请求线程）固化；监听线程看不到请求的 contextvars。
    queue_handler.addFilter(LogContextFilter())
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers.clear()
    root_logger.addHandler(queue_handler)

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
        logger.setLevel(logging.WARNING if name in {"httpx", "httpcore"} else level)
    apply_log_level_setting()
    apply_access_log_setting()

    _listener = listener
    _queue_handler = queue_handler
    if log_dir is not None:
        logging.getLogger(__name__).info("file logging enabled: %s (run stamp %s)", log_dir, _RUN_STAMP)
    if not _atexit_registered:
        atexit.register(stop_concurrent_logging)
        _atexit_registered = True
    return listener
