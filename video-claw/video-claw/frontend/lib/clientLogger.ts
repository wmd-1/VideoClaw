/**
 * 浏览器端日志采集（best-effort）：批量上报到后端 /api/client-logs，
 * 由后端落盘到 data/logs/frontend/frontend.log 与按用户/按会话日志。
 *
 * 约束：
 * - 日志链路自身失败必须静默：不得抛错、不得再触发新的日志（本模块用原生
 *   fetch，不经过 apiFetch，避免 apiFetch 的失败上报形成回环）。
 * - 发送状态机在 `lib/clientLogSender.mjs`：按字节+条数（≤50/批）分批，
 *   失败有界重试，4xx 不重试、5xx 与网络异常重试。
 * - 登录名在“事件产生时”快照，发送时按快照分组，跨身份不串号。
 * - URL 与错误文本（message/stack）中的 query 都按白名单脱敏。
 */

import {
  LOG_QUERY_KEYS,
  sanitizeTextForLog,
  sanitizeUrlForLog,
} from "@/lib/clientLogBatch.mjs";
import { ClientLogSendError, createClientLogSender } from "@/lib/clientLogSender.mjs";
import { withBasePath } from "@/lib/basePath";
import { getLoginName } from "@/lib/identityState";

export type ClientLogLevel = "debug" | "info" | "warn" | "error";

interface ClientLogEntry {
  ts: string;
  level: ClientLogLevel;
  event: string;
  message: string;
  url: string;
  session_id?: string;
}

const MAX_MESSAGE = 2000;
const MAX_EVENT = 80;
const MAX_URL = 500;

let installed = false;

function currentSessionId(): string | undefined {
  if (typeof window === "undefined") return undefined;
  try {
    const sid = new URLSearchParams(window.location.search).get(LOG_QUERY_KEYS[0])?.trim();
    return sid && /^[A-Za-z0-9_-]{1,64}$/.test(sid) ? sid : undefined;
  } catch {
    return undefined;
  }
}

/** 供内部与 apiFetch 复用的 URL 脱敏（path + session/stage）。 */
export { sanitizeUrlForLog };

function currentUrl(): string {
  if (typeof window === "undefined") return "";
  return sanitizeUrlForLog(window.location.href, MAX_URL);
}

function safeText(value: unknown): string {
  // 错误消息/堆栈里的 URL query 也按白名单脱敏（防止 User/token 经错误文本泄出）
  if (typeof value === "string") return sanitizeTextForLog(value);
  if (value instanceof Error) return sanitizeTextForLog(`${value.message}\n${value.stack || ""}`);
  try {
    return sanitizeTextForLog(JSON.stringify(value));
  } catch {
    return sanitizeTextForLog(String(value));
  }
}

async function sendBatch(entries: ClientLogEntry[], login: string): Promise<void> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (login) headers["X-User-Login-Name"] = login;
  const response = await fetch(withBasePath("/api/client-logs"), {
    method: "POST",
    headers,
    body: JSON.stringify({ entries }),
    keepalive: true,
  });
  if (!response.ok) {
    // 重试策略（4xx 不重试 / 5xx 重试）由状态机内置的 shouldRetryClientLog 决定
    throw new ClientLogSendError(response.status);
  }
}

const sender = createClientLogSender({
  send: (entries, login) => sendBatch(entries as ClientLogEntry[], login),
});

/** 记录一条浏览器日志；可在任意客户端代码中调用。 */
export function logClientEvent(level: ClientLogLevel, event: string, message: unknown): void {
  if (typeof window === "undefined") return;
  try {
    const entry: ClientLogEntry = {
      ts: new Date().toISOString(),
      level,
      event: String(event || "-").slice(0, MAX_EVENT),
      message: safeText(message).slice(0, MAX_MESSAGE),
      url: currentUrl(),
      session_id: currentSessionId(),
    };
    // 身份在事件产生时快照，flush 时不再重新读取
    sender.enqueue(entry, getLoginName());
  } catch {
    /* 采集失败静默 */
  }
}

/** 安装全局错误采集（幂等）：JS 异常、未处理 Promise 拒绝、页面隐藏时立即上报。 */
export function installClientLogCapture(): void {
  if (installed || typeof window === "undefined") return;
  installed = true;
  window.addEventListener("error", (event) => {
    const detail = event.error instanceof Error ? event.error : event.message;
    const source = sanitizeUrlForLog(event.filename || currentUrl(), MAX_URL);
    logClientEvent("error", "js_error", `${safeText(detail)} @ ${source}:${event.lineno || 0}`);
  });
  window.addEventListener("unhandledrejection", (event) => {
    logClientEvent("error", "unhandled_rejection", safeText(event.reason));
  });
  window.addEventListener("pagehide", () => sender.flush());
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") sender.flush();
  });
}
