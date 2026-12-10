export interface VideoGatePayload {
  per_user_session_blocked?: boolean;
  max_active_sessions_per_user?: number;
  video_gate_blocked?: boolean;
  max_active_video_users?: number;
  active_video_users?: number;
}

export interface VideoGateEvaluation {
  blocked: boolean;
  reason: 'session_busy' | 'users_full' | null;
  limit: number;
  activeUsers: number;
}

export function evaluateVideoGate(payload?: VideoGatePayload): VideoGateEvaluation;
