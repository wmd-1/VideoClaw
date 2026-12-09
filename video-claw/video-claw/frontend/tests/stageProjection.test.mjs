import test from 'node:test';
import assert from 'node:assert/strict';

import {
  deriveDownstreamStage,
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
