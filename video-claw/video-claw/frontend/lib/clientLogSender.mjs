/**
 * 浏览器日志发送状态机（无 DOM/Promise 环境依赖，可注入 send/计时器供 node 测试）：
 * - 队列上限、批量 flush、定时 flush；
 * - 失败按 planRetry 有界重试（重试上限 maxRetries，总尝试 = maxRetries + 1）；
 * - 重试使用独立定时：失败重入队时会清除已有普通 flush timer 并改为 retryDelayMs，
 *   不会被更早的普通 timer 缩短；
 * - 可重试判定内置：4xx（含 413/422/429）不重试，5xx 与网络异常重试。
 */
import { buildSendPlan, planRetry } from "./clientLogBatch.mjs";

export const SENDER_DEFAULTS = {
  maxQueue: 100,
  maxRetries: 2,
  flushDelayMs: 2000,
  retryDelayMs: 4000,
  flushBatch: 20,
};

/** 携带 HTTP 状态的上报错误（供重试策略判定）。 */
export class ClientLogSendError extends Error {
  constructor(status) {
    super(`client-logs ${status}`);
    this.name = "ClientLogSendError";
    this.status = status;
  }
}

/** 重试策略：4xx 属客户端/负载问题不重试；5xx 与网络异常可重试。 */
export function shouldRetryClientLog(error) {
  if (error instanceof ClientLogSendError) {
    return error.status >= 500;
  }
  return true;
}

export function createClientLogSender(options) {
  const {
    send,
    isRetryable = shouldRetryClientLog,
    now = () => Date.now(),
    setTimer = (fn, delayMs) => setTimeout(fn, delayMs),
    clearTimer = (handle) => clearTimeout(handle),
    maxQueue = SENDER_DEFAULTS.maxQueue,
    maxRetries = SENDER_DEFAULTS.maxRetries,
    flushDelayMs = SENDER_DEFAULTS.flushDelayMs,
    retryDelayMs = SENDER_DEFAULTS.retryDelayMs,
    flushBatch = SENDER_DEFAULTS.flushBatch,
  } = options;

  let queue = [];
  let timer = null;
  let timerDue = 0;
  // 重试退避等待中：新日志只入队，不允许普通 schedule 覆盖 retry timer
  let retryPending = false;

  function schedule(delayMs = flushDelayMs) {
    if (retryPending) return;
    if (delayMs === flushDelayMs && queue.length >= flushBatch) {
      flush();
      return;
    }
    const due = now() + delayMs;
    if (timer) {
      if (timerDue <= due) return;
      clearTimer(timer);
      timer = null;
    }
    timerDue = due;
    timer = setTimer(flush, delayMs);
  }

  function armRetryTimer() {
    // 重试必须按 retryDelayMs 退避：清除已有（可能更早的）普通 flush timer，
    // 并在等待期内禁止普通调度把 4000ms 反向缩短为 2000ms。
    if (timer) {
      clearTimer(timer);
      timer = null;
    }
    retryPending = true;
    timerDue = now() + retryDelayMs;
    timer = setTimer(flush, retryDelayMs);
  }

  function requeue(items) {
    const retry = planRetry(items, maxRetries);
    if (retry.length === 0) return;
    queue = [...retry, ...queue].slice(-maxQueue);
    armRetryTimer();
  }

  function flush() {
    if (timer) {
      clearTimer(timer);
      timer = null;
    }
    timerDue = 0;
    retryPending = false;
    if (queue.length === 0) return;
    const pending = queue;
    queue = [];
    for (const group of buildSendPlan(pending)) {
      for (const batch of group.batches) {
        try {
          void Promise.resolve(send(batch.entries, group.login)).catch((error) => {
            if (isRetryable(error)) requeue(batch.items);
          });
        } catch {
          /* send 同步抛错：按不可重试处理（环境不支持时重试无意义） */
        }
      }
    }
  }

  function enqueue(entry, login) {
    queue.push({ entry, attempts: 0, login });
    if (queue.length > maxQueue) queue.splice(0, queue.length - maxQueue);
    schedule();
  }

  return {
    enqueue,
    flush,
    pending: () => queue.length,
  };
}
