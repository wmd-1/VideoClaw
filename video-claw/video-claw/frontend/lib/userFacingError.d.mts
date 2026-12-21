export const USER_ERROR_FALLBACK: string;
export const USER_ITEM_ERROR_FALLBACK: string;

export function hasModelDetail(message: unknown): boolean;
export function userVisibleError(message: unknown, isAdmin: boolean, fallback?: string): string;
export function userVisibleOperationError(message: unknown, isAdmin: boolean, fallback?: string): string;
