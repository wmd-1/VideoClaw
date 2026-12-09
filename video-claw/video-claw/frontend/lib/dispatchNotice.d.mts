export interface DispatchNoticeProfile {
  dispatchable?: boolean;
  state?: string;
}

export interface DispatchNoticeInput {
  dispatchStopped?: boolean;
  dispatchEnabled?: boolean;
  profiles?: DispatchNoticeProfile[];
  activeStage?: string | null;
}

export const DISPATCH_CONGESTION_TEXT: string;
export const DISPATCH_CONFIG_GUIDANCE: string;

export function deriveDispatchNotice(input?: DispatchNoticeInput): string;
