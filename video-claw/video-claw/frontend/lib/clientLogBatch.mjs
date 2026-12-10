/**
 * 浏览器日志上报的纯函数工具（无 React/DOM 依赖，node --test 可直接验证）：
 * - splitEntriesByBytes：按字节与条数双维度分批（keepalive 体积 + 后端 50 条上限）；
 * - groupPendingByLogin：按事件产生时的登录名快照分组，跨身份不串号；
 * - planRetry：失败批次的有界重试计划；
 * - sanitizeUrlForLog：URL 只保留 path 与白名单 query（session/stage），
 *   避免把 User、token 等敏感参数写进日志。
 */

export const LOG_QUERY_KEYS = ["session", "stage"];

/** 与后端 `client_logs.MAX_ENTRIES` 对齐：单批超过 50 条会被 422 拒绝。 */
export const MAX_ENTRIES_PER_BATCH = 50;

const encoder = new TextEncoder();

function byteLength(text) {
  return encoder.encode(text).length;
}

/** 按 JSON 序列化后的字节数与条数分批；单条超限时仍单独成批（服务端会截断）。 */
export function splitEntriesByBytes(entries, maxBytes = 48 * 1024, maxEntries = MAX_ENTRIES_PER_BATCH) {
  const list = Array.isArray(entries) ? entries : [];
  const limit = Number.isInteger(maxEntries) && maxEntries > 0 ? maxEntries : MAX_ENTRIES_PER_BATCH;
  const emptySize = byteLength('{"entries":[]}');
  const batches = [];
  let current = [];
  let size = emptySize;
  for (const entry of list) {
    const entrySize = byteLength(JSON.stringify(entry)) + 1;
    const byteFull = current.length > 0 && size + entrySize > maxBytes;
    if (byteFull || current.length >= limit) {
      batches.push(current);
      current = [];
      size = emptySize;
    }
    current.push(entry);
    size += entrySize;
    if (size > maxBytes) {
      batches.push(current);
      current = [];
      size = emptySize;
    }
  }
  if (current.length > 0) batches.push(current);
  return batches;
}

/**
 * 按事件产生时记录的 login 快照分组（保持首次出现顺序）。
 * pending 元素形如 { entry, attempts, login }；返回 [{ login, items }]。
 */
export function groupPendingByLogin(pending) {
  const groups = new Map();
  for (const item of Array.isArray(pending) ? pending : []) {
    const login = typeof item?.login === "string" ? item.login : "";
    if (!groups.has(login)) groups.set(login, []);
    groups.get(login).push(item);
  }
  return Array.from(groups.entries()).map(([login, items]) => ({ login, items }));
}

/** 有界重试计划：已重试次数未到上限的条目递增后返回，超限的丢弃（总尝试 = maxRetries + 1）。 */
export function planRetry(batch, maxRetries = 2) {
  return (Array.isArray(batch) ? batch : [])
    .filter((item) => (item?.attempts ?? 0) < maxRetries)
    .map((item) => ({ ...item, attempts: (item.attempts ?? 0) + 1 }));
}

/**
 * 发送计划：先按 login 快照分组，再按字节/条数分批。
 * 返回 [{ login, batches: [{ entries, items }] }]，items 与 entries 一一对应，
 * 供失败重入队使用；同一批请求只携带一个身份头。
 */
export function buildSendPlan(pending, maxBytes = 48 * 1024, maxEntries = MAX_ENTRIES_PER_BATCH) {
  const plan = [];
  for (const group of groupPendingByLogin(pending)) {
    const batches = splitEntriesByBytes(
      group.items.map((item) => item.entry),
      maxBytes,
      maxEntries,
    );
    let cursor = 0;
    plan.push({
      login: group.login,
      batches: batches.map((entries) => {
        const items = group.items.slice(cursor, cursor + entries.length);
        cursor += entries.length;
        return { entries, items };
      }),
    });
  }
  return plan;
}

/** 仅保留 pathname 与白名单 query；解析失败时做保守截断。 */
export function sanitizeUrlForLog(raw, maxLength = 500) {
  const text = String(raw ?? "");
  if (!text) return "";
  let pathname = text;
  let search = "";
  try {
    const url = new URL(text, "http://local");
    pathname = url.pathname;
    search = url.search;
  } catch {
    const index = text.indexOf("?");
    if (index >= 0) {
      pathname = text.slice(0, index);
      search = text.slice(index);
    }
  }
  const params = new URLSearchParams(search);
  const kept = new URLSearchParams();
  for (const key of LOG_QUERY_KEYS) {
    const value = params.get(key);
    if (value) kept.set(key, value);
  }
  const query = kept.toString();
  const result = `${pathname}${query ? `?${query}` : ""}`;
  return maxLength > 0 ? result.slice(0, maxLength) : result;
}

// 文本中的绝对/站内 URL（带 query）；用于错误消息/堆栈的二次脱敏
const URL_IN_TEXT_RE = /https?:\/\/[^\s"'<>`\\]+|\/[A-Za-z0-9_\-./]*\?[^\s"'<>`\\]+/g;
// 裸 query 片段（如错误文本里只有 `?User=...&token=...`）
const QUERY_IN_TEXT_RE = /\?[A-Za-z0-9_.~%\-]+=[^\s"'<>`\\]*(?:&[^\s"'<>`\\]*)*/g;

function sanitizeQueryText(raw) {
  const params = new URLSearchParams(raw.slice(1));
  const kept = new URLSearchParams();
  for (const key of LOG_QUERY_KEYS) {
    const value = params.get(key);
    if (value) kept.set(key, value);
  }
  const query = kept.toString();
  return query ? `?${query}` : "";
}

/** 把一段自由文本中的所有 URL query（含裸 query 片段）按白名单脱敏。 */
export function sanitizeTextForLog(raw, maxLength = 0) {
  const text = String(raw ?? "");
  if (!text) return "";
  const scrubbed = text
    .replace(URL_IN_TEXT_RE, (match) => sanitizeUrlForLog(match, 0))
    .replace(QUERY_IN_TEXT_RE, (match) => sanitizeQueryText(match));
  return maxLength > 0 ? scrubbed.slice(0, maxLength) : scrubbed;
}
