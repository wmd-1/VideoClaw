import test from 'node:test';
import assert from 'node:assert/strict';

import { evaluateVideoGate } from '../lib/videoGate.mjs';

test('per-user session block takes precedence', () => {
  assert.deepEqual(
    evaluateVideoGate({
      per_user_session_blocked: true,
      max_active_sessions_per_user: 1,
      video_gate_blocked: true,
      max_active_video_users: 3,
      active_video_users: 3,
    }),
    { blocked: true, reason: 'session_busy', limit: 1, activeUsers: 0 },
  );
});

test('global user limit blocks new users', () => {
  assert.deepEqual(
    evaluateVideoGate({
      video_gate_blocked: true,
      max_active_video_users: 3,
      active_video_users: 3,
    }),
    { blocked: true, reason: 'users_full', limit: 3, activeUsers: 3 },
  );
});

test('allowed payload is not blocked', () => {
  assert.deepEqual(evaluateVideoGate({}), {
    blocked: false,
    reason: null,
    limit: 0,
    activeUsers: 0,
  });
});
