/**
 * 视频生成准入判定纯函数，供 WorkflowPanel 与 node:test 共用。
 *
 * 优先级：当前用户已在其他 session 生成 → 单用户单 session；
 * 其次才是全局同时生成用户数上限。后端仍会在执行入口与入队时复核。
 */
export function evaluateVideoGate(payload = {}) {
  if (payload.per_user_session_blocked) {
    return {
      blocked: true,
      reason: 'session_busy',
      limit: Number(payload.max_active_sessions_per_user) || 0,
      activeUsers: 0,
    };
  }
  if (payload.video_gate_blocked) {
    return {
      blocked: true,
      reason: 'users_full',
      limit: Number(payload.max_active_video_users) || 0,
      activeUsers: Number(payload.active_video_users) || 0,
    };
  }
  return { blocked: false, reason: null, limit: 0, activeUsers: 0 };
}
