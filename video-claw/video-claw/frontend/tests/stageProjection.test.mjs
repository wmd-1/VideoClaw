import test from 'node:test';
import assert from 'node:assert/strict';

import {
  clampStageToFrontier,
  deriveDownstreamStage,
  deriveFrontierStage,
  isPendingFrontierOwned,
  isStageAccessible,
  resolveBackendCurrentStage,
  selectResumeStage,
} from '../lib/stageProjection.mjs';

const ORDER = [
  'script_generation',
  'character_design',
  'storyboard',
  'reference_generation',
  'prompt_rewrite',
  'video_generation',
  'post_production',
];

test('URL target wins over current_stage', () => {
  assert.equal(
    selectResumeStage({
      targetStage: 'reference_generation',
      currentStage: 'storyboard',
      stageOrder: ORDER,
    }),
    'reference_generation',
  );
});

test('storyboard stop point is not replaced by a waiting video stage', () => {
  // 分镜已完成并停在 storyboard；video_generation 只是因占位条目等待，
  // 不属于已确认执行的停点。
  assert.equal(
    selectResumeStage({
      targetStage: null,
      currentStage: 'storyboard',
      runningStage: null,
      lastCompleted: 'storyboard',
      stageOrder: ORDER,
    }),
    'storyboard',
  );
});

test('running stage is the fallback when current_stage is missing', () => {
  assert.equal(
    selectResumeStage({
      currentStage: null,
      runningStage: 'character_design',
      lastCompleted: 'script_generation',
      stageOrder: ORDER,
    }),
    'character_design',
  );
});

test('last completed stage is used when no current or running stage', () => {
  assert.equal(
    selectResumeStage({
      currentStage: null,
      runningStage: null,
      lastCompleted: 'storyboard',
      stageOrder: ORDER,
    }),
    'storyboard',
  );
});

test('unknown stages fall back to the first stage', () => {
  assert.equal(
    selectResumeStage({
      targetStage: 'not-a-stage',
      currentStage: 'init',
      stageOrder: ORDER,
    }),
    'script_generation',
  );
});

test('pending, waiting and stopped downstream stages are not treated as started', () => {
  assert.equal(
    deriveDownstreamStage({
      stageOrder: ORDER,
      activeStage: 'storyboard',
      stageStates: {
        reference_generation: { status: 'pending' },
        prompt_rewrite: { status: 'waiting' },
        video_generation: { status: 'stopped' },
      },
    }),
    null,
  );
});

test('completed, running and error downstream stages are treated as started', () => {
  assert.equal(
    deriveDownstreamStage({
      stageOrder: ORDER,
      activeStage: 'storyboard',
      stageStates: {
        reference_generation: { status: 'completed' },
        prompt_rewrite: { status: 'waiting' },
      },
    }),
    'reference_generation',
  );
  assert.equal(
    deriveDownstreamStage({
      stageOrder: ORDER,
      activeStage: 'storyboard',
      stageStates: {
        reference_generation: { status: 'waiting' },
        prompt_rewrite: { status: 'running' },
      },
    }),
    'prompt_rewrite',
  );
  assert.equal(
    deriveDownstreamStage({
      stageOrder: ORDER,
      activeStage: 'storyboard',
      stageStates: {
        reference_generation: { status: 'waiting' },
        prompt_rewrite: { status: 'error' },
      },
    }),
    'prompt_rewrite',
  );
});

test('downstream statuses beyond the current stop point are not treated as advanced', () => {
  // 分镜正在执行/等待确认时，后处理阶段即使残留 completed 也不得显示“后续已推进”，
  // 否则分镜阶段的「确认并进入下一步」会被误隐藏。
  assert.equal(
    deriveDownstreamStage({
      stageOrder: ORDER,
      activeStage: 'storyboard',
      currentStage: 'storyboard',
      stageStates: {
        reference_generation: { status: 'completed' },
        prompt_rewrite: { status: 'completed' },
        video_generation: { status: 'completed' },
        post_production: { status: 'completed' },
      },
    }),
    null,
  );
  // 停点推进到视频阶段后，视频阶段本身属于“已到达”，后处理仍不可算已推进。
  assert.equal(
    deriveDownstreamStage({
      stageOrder: ORDER,
      activeStage: 'storyboard',
      currentStage: 'video_generation',
      stageStates: {
        reference_generation: { status: 'completed' },
        video_generation: { status: 'running' },
        post_production: { status: 'completed' },
      },
    }),
    'reference_generation',
  );
});

test('stage access is limited to the current stop point and earlier stages', () => {
  assert.equal(
    isStageAccessible({ stageOrder: ORDER, stage: 'storyboard', currentStage: 'storyboard' }),
    true,
  );
  assert.equal(
    isStageAccessible({ stageOrder: ORDER, stage: 'script_generation', currentStage: 'storyboard' }),
    true,
  );
  assert.equal(
    isStageAccessible({ stageOrder: ORDER, stage: 'post_production', currentStage: 'storyboard' }),
    false,
  );
  assert.equal(
    isStageAccessible({ stageOrder: ORDER, stage: 'video_generation', currentStage: 'video_generation' }),
    true,
  );
  // 停点未知时 fail-closed：只放行第一个启用阶段，不再全部放开。
  assert.equal(
    isStageAccessible({ stageOrder: ORDER, stage: 'script_generation', currentStage: null }),
    true,
  );
  assert.equal(
    isStageAccessible({ stageOrder: ORDER, stage: 'post_production', currentStage: null }),
    false,
  );
});

test('unknown, init and disabled stop points resolve to a concrete frontier', () => {
  assert.equal(
    deriveFrontierStage({
      stageOrder: ORDER,
      allStageOrder: ORDER,
      currentStage: 'init',
      stageStates: {},
    }),
    'script_generation',
  );
  assert.equal(
    deriveFrontierStage({
      stageOrder: ORDER,
      allStageOrder: ORDER,
      currentStage: null,
      stageStates: {
        script_generation: { status: 'completed' },
        character_design: { status: 'pending' },
      },
    }),
    'character_design',
  );
  // 停点被开关关闭：回落到全量顺序中的前一个启用阶段。
  assert.equal(
    deriveFrontierStage({
      stageOrder: ORDER.filter(stage => stage !== 'prompt_rewrite'),
      allStageOrder: ORDER,
      currentStage: 'prompt_rewrite',
      stageStates: {},
    }),
    'reference_generation',
  );
  assert.equal(
    deriveFrontierStage({
      stageOrder: ORDER,
      allStageOrder: ORDER,
      currentStage: 'prompt_rewrite',
      stageStates: {},
    }),
    'prompt_rewrite',
  );
  // 停点未知但仍有运行阶段：以运行阶段为前沿。
  assert.equal(
    deriveFrontierStage({
      stageOrder: ORDER,
      allStageOrder: ORDER,
      currentStage: null,
      stageStates: {
        script_generation: { status: 'completed' },
        character_design: { status: 'completed' },
        storyboard: { status: 'running' },
      },
    }),
    'storyboard',
  );
  // 全部启用阶段已完成：取最后一个阶段，避免把已完成会话全部锁死。
  assert.equal(
    deriveFrontierStage({
      stageOrder: ORDER,
      allStageOrder: ORDER,
      currentStage: null,
      stageStates: Object.fromEntries(ORDER.map(stage => [stage, { status: 'completed' }])),
    }),
    'post_production',
  );
});

test('pending optimistic frontier survives a stale backend stop point', () => {
  const pendingFrontier = { from: 'storyboard', to: 'reference_generation' };
  // /continue 成功后后端仍停在刚确认阶段：保留乐观前沿，不能重新锁死下一阶段。
  assert.deepEqual(
    resolveBackendCurrentStage({
      backendStage: 'storyboard',
      pendingFrontier,
      allStageOrder: ORDER,
    }),
    { stage: 'reference_generation', keepPending: true },
  );
  // 后端已经前移到目标阶段：以后端为准并清除标记。
  assert.deepEqual(
    resolveBackendCurrentStage({
      backendStage: 'reference_generation',
      pendingFrontier,
      allStageOrder: ORDER,
    }),
    { stage: 'reference_generation', keepPending: false },
  );
  // 后端回退到更早阶段（剧本结构变更）：以后端为准，让剧本重新显示确认入口。
  assert.deepEqual(
    resolveBackendCurrentStage({
      backendStage: 'script_generation',
      pendingFrontier,
      allStageOrder: ORDER,
    }),
    { stage: 'script_generation', keepPending: false },
  );
  // 停点被重置为 null：清除乐观标记，交给 deriveFrontierStage 归一。
  assert.deepEqual(
    resolveBackendCurrentStage({
      backendStage: null,
      pendingFrontier,
      allStageOrder: ORDER,
    }),
    { stage: null, keepPending: false },
  );
  // 没有乐观标记时直接采用后端停点。
  assert.deepEqual(
    resolveBackendCurrentStage({
      backendStage: 'storyboard',
      pendingFrontier: null,
      allStageOrder: ORDER,
    }),
    { stage: 'storyboard', keepPending: false },
  );
});

test('pending frontier is owned by session token', () => {
  const pending = {
    sid: 'session-a',
    gen: 1,
    from: 'storyboard',
    to: 'reference_generation',
  };
  assert.equal(isPendingFrontierOwned(pending, { sid: 'session-a', gen: 1 }), true);
  // 同 sid 但代数变了（切走再切回）也不算同一归属。
  assert.equal(isPendingFrontierOwned(pending, { sid: 'session-a', gen: 2 }), false);
  assert.equal(isPendingFrontierOwned(pending, { sid: 'session-b', gen: 1 }), false);
  assert.equal(isPendingFrontierOwned(null, { sid: 'session-a', gen: 1 }), false);
  assert.equal(isPendingFrontierOwned(pending, null), false);
});

test('locked URL target falls back to the current stop point', () => {
  assert.equal(
    clampStageToFrontier({ stage: 'post_production', currentStage: 'storyboard', stageOrder: ORDER }),
    'storyboard',
  );
  assert.equal(
    clampStageToFrontier({ stage: 'script_generation', currentStage: 'storyboard', stageOrder: ORDER }),
    'script_generation',
  );
  // 停点未知时 fail-closed 回落到第一个启用阶段。
  assert.equal(
    clampStageToFrontier({ stage: 'post_production', currentStage: null, stageOrder: ORDER }),
    'script_generation',
  );
  // 不在启用列表的阶段不按“未解锁”夹取，保留给 StageDisabledNotice 呈现。
  assert.equal(
    clampStageToFrontier({
      stage: 'reference_generation',
      currentStage: 'storyboard',
      stageOrder: ORDER.filter(stage => stage !== 'reference_generation'),
    }),
    'reference_generation',
  );
});
