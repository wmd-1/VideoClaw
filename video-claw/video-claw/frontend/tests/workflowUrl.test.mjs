import test from 'node:test';
import assert from 'node:assert/strict';

import { buildStageExecutePath, buildWorkflowUrl, withPreservedUser } from '../lib/workflowUrl.mjs';

test('buildWorkflowUrl keeps User and rewrites session/stage', () => {
  assert.equal(
    buildWorkflowUrl('?User=yy&session=old&stage=old-stage', 'sid-1', 'character_design'),
    '/?User=yy&session=sid-1&stage=character_design',
  );
});

test('buildWorkflowUrl keeps User when no session', () => {
  assert.equal(buildWorkflowUrl('?User=yy&session=old&stage=old-stage', null), '/?User=yy');
});

test('buildWorkflowUrl drops stale stage when stage is empty', () => {
  assert.equal(buildWorkflowUrl('?User=yy', 'sid-1', null), '/?User=yy&session=sid-1');
});

test('buildWorkflowUrl returns bare home without any parameters', () => {
  assert.equal(buildWorkflowUrl('', null), '/');
});

test('withPreservedUser keeps User on navigation but drops session/stage', () => {
  assert.equal(
    withPreservedUser('/settings', '?User=yy&session=sid-1&stage=script_generation'),
    '/settings?User=yy',
  );
});

test('withPreservedUser does not override an explicit User in the target', () => {
  assert.equal(withPreservedUser('/settings?User=other', '?User=yy'), '/settings?User=other');
});

test('buildStageExecutePath points at the streaming prompt_rewrite endpoint', () => {
  assert.equal(
    buildStageExecutePath('sid-1', 'prompt_rewrite'),
    '/api/project/sid-1/execute/prompt_rewrite',
  );
});
