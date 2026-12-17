import test from 'node:test';
import assert from 'node:assert/strict';

import {
  DISPATCH_CONFIG_GUIDANCE,
  DISPATCH_CONGESTION_TEXT,
  deriveDispatchNotice,
} from '../lib/dispatchNotice.mjs';

test('调度停用或停摆显示拥堵', () => {
  assert.equal(
    deriveDispatchNotice({ dispatchStopped: true, profiles: [] }),
    DISPATCH_CONGESTION_TEXT,
  );
  assert.equal(
    deriveDispatchNotice({ dispatchEnabled: false, profiles: [] }),
    DISPATCH_CONGESTION_TEXT,
  );
});

test('有可派发池时不提示，即使另一个池 busy', () => {
  const notice = deriveDispatchNotice({
    profiles: [
      { state: 'busy', dispatchable: false },
      { state: 'ready', dispatchable: true },
    ],
    activeStage: 'video_generation',
  });
  assert.equal(notice, '');
});

test('只有 busy 池时显示拥堵，不显示暂无就绪', () => {
  const notice = deriveDispatchNotice({
    profiles: [{ state: 'busy', dispatchable: false }],
    activeStage: 'storyboard',
  });
  assert.equal(notice, DISPATCH_CONGESTION_TEXT);
  assert.notEqual(notice, DISPATCH_CONFIG_GUIDANCE);
});

test('视频阶段没有可派发池时显示拥堵', () => {
  assert.equal(
    deriveDispatchNotice({
      profiles: [{ state: 'not_ready', dispatchable: false }],
      activeStage: 'video_generation',
    }),
    DISPATCH_CONGESTION_TEXT,
  );
});

test('非视频阶段且没有 busy 池时才显示配置引导', () => {
  assert.equal(
    deriveDispatchNotice({
      profiles: [{ state: 'not_ready', dispatchable: false }],
      activeStage: 'storyboard',
    }),
    DISPATCH_CONFIG_GUIDANCE,
  );
  assert.equal(
    deriveDispatchNotice({ profiles: [], activeStage: 'storyboard' }),
    DISPATCH_CONFIG_GUIDANCE,
  );
});

test('池 ready 但因探针暂不可派发时显示拥堵而不是暂无就绪', () => {
  assert.equal(
    deriveDispatchNotice({
      profiles: [{ state: 'ready', dispatchable: false, blocking_reasons: ['probe_unknown'] }],
      activeStage: 'storyboard',
    }),
    DISPATCH_CONGESTION_TEXT,
  );
});
