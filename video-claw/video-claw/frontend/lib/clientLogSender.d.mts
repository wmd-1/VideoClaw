export interface SenderOptions {
  send: (entries: unknown[], login: string) => unknown;
  isRetryable?: (error: unknown) => boolean;
  now?: () => number;
  setTimer?: (fn: () => void, delayMs: number) => unknown;
  clearTimer?: (handle: unknown) => void;
  maxQueue?: number;
  maxRetries?: number;
  flushDelayMs?: number;
  retryDelayMs?: number;
  flushBatch?: number;
}

export interface ClientLogSender {
  enqueue(entry: unknown, login: string): void;
  flush(): void;
  pending(): number;
}

export const SENDER_DEFAULTS: {
  maxQueue: number;
  maxRetries: number;
  flushDelayMs: number;
  retryDelayMs: number;
  flushBatch: number;
};

export class ClientLogSendError extends Error {
  readonly status: number;
  constructor(status: number);
}

export function shouldRetryClientLog(error: unknown): boolean;

export function createClientLogSender(options: SenderOptions): ClientLogSender;
