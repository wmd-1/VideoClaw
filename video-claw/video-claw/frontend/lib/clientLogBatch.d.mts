export const LOG_QUERY_KEYS: string[];

export const MAX_ENTRIES_PER_BATCH: number;

export function splitEntriesByBytes<T>(entries: T[], maxBytes?: number, maxEntries?: number): T[][];

export interface PendingLike {
  attempts?: number;
  login?: string;
}

export function groupPendingByLogin<T extends PendingLike>(
  pending: T[],
): { login: string; items: T[] }[];

export function planRetry<T extends PendingLike>(batch: T[], maxRetries?: number): T[];

export interface SendBatch<T extends PendingLike> {
  entries: unknown[];
  items: T[];
}

export interface SendGroup<T extends PendingLike> {
  login: string;
  batches: SendBatch<T>[];
}

export function buildSendPlan<T extends PendingLike>(
  pending: T[],
  maxBytes?: number,
  maxEntries?: number,
): SendGroup<T>[];

export function sanitizeUrlForLog(raw: unknown, maxLength?: number): string;

export function sanitizeTextForLog(raw: unknown, maxLength?: number): string;
