# -*- coding: utf-8 -*-
"""OpenHarness Sidecar HTTP Client（openharness-upload-storyboard-rewrite 4.1）。

- 调用 POST {base_url}/storyboard-rewrite，健康检查 GET /healthz，取消通知 POST /storyboard-rewrite/{request_id}/cancel；
- 客户端侧信号量并发限制；取消或超时时中止 HTTP 请求并尽力通知 wrapper 终止子进程组；
- 后端不接触模型 API Key；异常与日志不携带凭据。
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Callable, Dict, Optional

import httpx

logger = logging.getLogger(__name__)

# 事件循环 -> (并发上限 -> 信号量)：同一事件循环内的多个 Agent 实例共享同一并发预算
_LOOP_SEMAPHORES: Dict[int, Dict[int, asyncio.Semaphore]] = {}


def _get_semaphore(limit: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    loop_map = _LOOP_SEMAPHORES.setdefault(id(loop), {})
    if limit not in loop_map:
        loop_map[limit] = asyncio.Semaphore(limit)
    return loop_map[limit]


class OpenHarnessError(RuntimeError):
    """Sidecar 调用可读错误；code 区分失败类别，message 已脱敏。"""

    def __init__(self, code: str, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


_CODE_BY_STATUS = {
    400: "invalid_request",
    422: "invalid_request",
    502: "oh_failed",
    503: "model_not_configured",
    504: "timeout",
}


class OpenHarnessClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 600.0,
        max_concurrency: int = 2,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.timeout = float(timeout or 600)
        self.max_concurrency = max(1, int(max_concurrency or 2))
        self._transport = transport
        # 客户端 HTTP 读超时略大于 wrapper 内 oh 超时，优先接收 wrapper 结构化的 504
        self._http_timeout = self.timeout + 20.0

    async def healthz(self) -> Dict[str, Any]:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=10.0, transport=self._transport) as client:
            resp = await client.get("/healthz")
            if resp.status_code != 200:
                raise OpenHarnessError("unavailable", f"OpenHarness 服务健康检查返回 HTTP {resp.status_code}", resp.status_code)
            return resp.json()

    async def storyboard_rewrite(
        self,
        *,
        session_id: str,
        script_text: str,
        asset_manifest: str,
        options: Optional[Dict[str, Any]] = None,
        request_id: str = "",
        cancellation_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """调用一次全量分镜与改写，成功返回 {"result": {...}, "meta": {...}}。

        失败抛 OpenHarnessError；外部任务被取消（CancelledError）时发送取消通知并继续抛出。
        """
        if not self.base_url:
            raise OpenHarnessError("model_not_configured", "OpenHarness 服务地址未配置")
        rid = str(request_id or uuid.uuid4().hex)
        payload: Dict[str, Any] = {
            "session_id": str(session_id or ""),
            "request_id": rid,
            "script_text": str(script_text or ""),
            "asset_manifest": str(asset_manifest or ""),
            "options": dict(options or {}),
        }

        sem = _get_semaphore(self.max_concurrency)
        # 预取消检查：在拿锁前与拿锁后各检查一次，避免排队期间取消仍发起请求
        if cancellation_check and cancellation_check():
            await self._notify_cancel(rid)
            raise RuntimeError("Agent [OpenHarnessStoryboard] cancelled by user")

        async with sem:
            if cancellation_check and cancellation_check():
                await self._notify_cancel(rid)
                raise RuntimeError("Agent [OpenHarnessStoryboard] cancelled by user")
            http_client = httpx.AsyncClient(
                base_url=self.base_url, timeout=self._http_timeout, transport=self._transport
            )
            post_task = asyncio.create_task(http_client.post("/storyboard-rewrite", json=payload))
            watcher_task = None
            cancelled_by_signal = {"flag": False}
            if cancellation_check is not None:
                async def _watch_cancel() -> None:
                    while not post_task.done():
                        if cancellation_check():
                            cancelled_by_signal["flag"] = True
                            post_task.cancel()
                            return
                        await asyncio.sleep(0.2)

                watcher_task = asyncio.create_task(_watch_cancel())
            try:
                resp = await asyncio.wait_for(post_task, timeout=self._http_timeout + 5.0)
            except asyncio.CancelledError:
                # 外部任务取消或会话停止信号：中止 HTTP 连接并通知 wrapper 终止子进程组
                if not post_task.done():
                    post_task.cancel()
                try:
                    await asyncio.shield(self._safe_cancel(rid))
                except Exception:  # noqa: BLE001
                    pass
                if cancelled_by_signal["flag"] or (cancellation_check and cancellation_check()):
                    raise RuntimeError("Agent [OpenHarnessStoryboard] cancelled by user") from None
                raise
            except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
                if not post_task.done():
                    post_task.cancel()
                await self._safe_cancel(rid)
                raise OpenHarnessError("timeout", f"OpenHarness 调用超时（超过 {self.timeout:g}s）") from exc
            except httpx.HTTPError as exc:
                await self._safe_cancel(rid)
                raise OpenHarnessError("unavailable", f"无法连接 OpenHarness 服务：{type(exc).__name__}") from exc
            finally:
                if watcher_task is not None:
                    watcher_task.cancel()
                    try:
                        await watcher_task
                    except (asyncio.CancelledError, Exception):
                        pass
                try:
                    await http_client.aclose()
                except Exception:  # noqa: BLE001
                    pass

        if resp.status_code != 200:
            code = _CODE_BY_STATUS.get(resp.status_code, "oh_failed")
            detail = self._safe_error_detail(resp)
            raise OpenHarnessError(
                code,
                f"OpenHarness 分镜改写失败（HTTP {resp.status_code}，{code}）：{detail}",
                resp.status_code,
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise OpenHarnessError("protocol_error", "OpenHarness 响应不是合法 JSON") from exc
        if not isinstance(body, dict) or not isinstance(body.get("result"), dict):
            raise OpenHarnessError("oh_failed", "OpenHarness 响应缺少 result 对象")
        return body

    async def estimate_duration(
        self,
        *,
        script_text: str,
        session_id: str = "",
        timeout: float = 120.0,
        request_id: str = "",
        cancellation_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """调用 Sidecar /duration-estimate 让 OpenHarness 通读全本评估时长；成功返回 {result, meta}。

        失败抛 OpenHarnessError；由调用方决定是否降级为兜底估算。
        """
        if not self.base_url:
            raise OpenHarnessError("model_not_configured", "OpenHarness 服务地址未配置")
        timeout_s = max(10.0, float(timeout or 120))
        http_timeout = timeout_s + 20.0
        rid = str(request_id or uuid.uuid4().hex)
        payload = {
            "session_id": str(session_id or ""),
            "request_id": rid,
            "script_text": str(script_text or ""),
            "options": {"timeout": timeout_s, "max_turns": 3},
        }
        sem = _get_semaphore(self.max_concurrency)
        if cancellation_check and cancellation_check():
            await self._notify_cancel(rid)
            raise RuntimeError("Agent [OpenHarnessDuration] cancelled by user")

        async with sem:
            if cancellation_check and cancellation_check():
                await self._notify_cancel(rid)
                raise RuntimeError("Agent [OpenHarnessDuration] cancelled by user")
            http_client = httpx.AsyncClient(base_url=self.base_url, timeout=http_timeout, transport=self._transport)
            post_task = asyncio.create_task(http_client.post("/duration-estimate", json=payload))
            watcher_task = None
            cancelled_by_signal = {"flag": False}
            if cancellation_check is not None:
                async def _watch_cancel() -> None:
                    while not post_task.done():
                        if cancellation_check():
                            cancelled_by_signal["flag"] = True
                            post_task.cancel()
                            return
                        await asyncio.sleep(0.2)
                watcher_task = asyncio.create_task(_watch_cancel())
            try:
                resp = await asyncio.wait_for(post_task, timeout=http_timeout + 5.0)
            except asyncio.CancelledError:
                if not post_task.done():
                    post_task.cancel()
                try:
                    await asyncio.shield(self._safe_cancel(rid))
                except Exception:  # noqa: BLE001
                    pass
                if cancelled_by_signal["flag"] or (cancellation_check and cancellation_check()):
                    raise RuntimeError("Agent [OpenHarnessDuration] cancelled by user") from None
                raise
            except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
                if not post_task.done():
                    post_task.cancel()
                await self._safe_cancel(rid)
                raise OpenHarnessError("timeout", f"OpenHarness 时长评估超时（超过 {timeout_s:g}s）") from exc
            except httpx.HTTPError as exc:
                await self._safe_cancel(rid)
                raise OpenHarnessError("unavailable", f"无法连接 OpenHarness 服务：{type(exc).__name__}") from exc
            finally:
                if watcher_task is not None:
                    watcher_task.cancel()
                    try:
                        await watcher_task
                    except (asyncio.CancelledError, Exception):  # noqa: BLE001
                        # CancelledError 在 Python 3.8+ 属于 BaseException，必须显式捕获，否则会逃逸取消整个导入任务
                        pass
                try:
                    await http_client.aclose()
                except Exception:  # noqa: BLE001
                    pass

        if resp.status_code != 200:
            code = _CODE_BY_STATUS.get(resp.status_code, "oh_failed")
            detail = self._safe_error_detail(resp)
            raise OpenHarnessError(
                code,
                f"OpenHarness 时长评估失败（HTTP {resp.status_code}，{code}）：{detail}",
                resp.status_code,
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise OpenHarnessError("protocol_error", "OpenHarness 时长评估响应不是合法 JSON") from exc
        if not isinstance(body, dict) or not isinstance(body.get("result"), dict):
            raise OpenHarnessError("oh_failed", "OpenHarness 时长评估响应缺少 result 对象")
        return body

    @staticmethod
    def _safe_error_detail(resp: httpx.Response) -> str:
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            return f"非 JSON 响应（{len(resp.content or b'')} 字节）"
        if isinstance(data, dict):
            detail = data.get("detail")
            if isinstance(detail, dict):
                err_code = detail.get("code") or detail.get("error_code") or ""
                msg = detail.get("message") or detail.get("reason") or ""
                return f"{err_code} {msg}".strip()[:300] or "请求失败"
            if isinstance(detail, list):
                return "参数校验失败"
            if detail is not None:
                return str(detail)[:300]
            for key in ("message", "error", "code"):
                if data.get(key) is not None:
                    return str(data[key])[:300]
        return "请求失败"

    async def _safe_cancel(self, request_id: str) -> None:
        try:
            await self._notify_cancel(request_id)
        except Exception:  # noqa: BLE001 - 清理失败不覆盖原始错误
            pass

    async def _notify_cancel(self, request_id: str) -> None:
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url, timeout=5.0, transport=self._transport
            ) as client:
                await client.post(f"/storyboard-rewrite/{request_id}/cancel")
        except Exception as exc:  # noqa: BLE001
            logger.debug("[OpenHarnessClient] cancel notify failed (%s): %s", type(exc).__name__, exc)


__all__ = ["OpenHarnessClient", "OpenHarnessError"]
