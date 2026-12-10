import test from 'node:test';
import assert from 'node:assert/strict';

import { resolveDurationPolicyNotice } from '../lib/durationPolicyNotice.mjs';

test('失败不得提示完成', () => {
  const notice = resolveDurationPolicyNotice({ status: 'error', error: '模型不可用' });
  assert.equal(notice.kind, 'error');
  assert.match(notice.text, /模型不可用/);
  assert.doesNotMatch(notice.text, /已完成/);
});

test('等待确认时必须提示去确认，不得提示完成', () => {
  const notice = resolveDurationPolicyNotice({ status: 'waiting' });
  assert.equal(notice.kind, 'confirm');
  assert.match(notice.text, /确认/);
  assert.doesNotMatch(notice.text, /已完成/);
});

test('reconfirm 同样需要提示确认', () => {
  const notice = resolveDurationPolicyNotice({ status: 'completed', reconfirm: true });
  assert.equal(notice.kind, 'confirm');
});

test('成功完成才提示已完成', () => {
  const notice = resolveDurationPolicyNotice({ status: 'completed' });
  assert.equal(notice.kind, 'done');
  assert.match(notice.text, /已完成/);
});
