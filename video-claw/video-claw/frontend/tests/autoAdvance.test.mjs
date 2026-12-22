// 自动托管 / 一键生成：阶段推进决策与自动续跑条件（表驱动回归）
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  decideAutoAdvance,
  isAutoContinueStatus,
  shouldAutoResumeStage,
} from '../lib/autoAdvance.mjs';

test('completed / waiting / reconfirm / session_completed 自动继续', () => {
  for (const status of ['completed', 'session_completed', 'waiting', 'reconfirm']) {
    assert.equal(isAutoContinueStatus(status), true, `应自动推进: ${status}`);
  }
});

test('running / error / stopped / pending / 未知状态不自动推进', () => {
  for (const status of ['running', 'error', 'stopped', 'pending', 'idle', '', null, undefined]) {
    assert.equal(isAutoContinueStatus(status), false, `不应自动推进: ${String(status)}`);
  }
});

test('decideAutoAdvance：非自动模式统一 manual（不改变手动停点行为）', () => {
  for (const status of ['completed', 'waiting', 'reconfirm', 'running', 'error', 'stopped', 'pending']) {
    assert.equal(decideAutoAdvance({ autoMode: false, status }), 'manual', `手动模式: ${status}`);
  }
});

test('decideAutoAdvance：自动模式按状态分流 continue / poll / stop', () => {
  const table = [
    ['completed', 'continue'],
    ['session_completed', 'continue'],
    ['waiting', 'continue'],
    ['reconfirm', 'continue'],
    ['running', 'poll'],
    ['error', 'stop'],
    ['stopped', 'stop'],
    ['pending', 'stop'],
    ['idle', 'stop'],
    ['unknown_state', 'stop'],
    ['', 'stop'],
    [null, 'stop'],
    [undefined, 'stop'],
  ];
  for (const [status, expected] of table) {
    assert.equal(
      decideAutoAdvance({ autoMode: true, status }),
      expected,
      `自动模式 ${String(status)} 应得到 ${expected}`,
    );
  }
});

test('shouldAutoResumeStage：可自动续跑的正常停点', () => {
  assert.equal(shouldAutoResumeStage({
    autoMode: true,
    frontierStage: 'character_design',
    stageStatus: 'waiting',
    resumeKey: 'sid:stage:waiting',
  }), true);
  assert.equal(shouldAutoResumeStage({
    autoMode: true,
    frontierStage: 'character_design',
    stageStatus: 'completed',
    resumeKey: 'sid:stage:completed',
  }), true);
  // 已尝试过不同停点（例如上一阶段）后允许新停点续跑
  assert.equal(shouldAutoResumeStage({
    autoMode: true,
    frontierStage: 'character_design',
    stageStatus: 'waiting',
    triedKey: 'sid:prev:waiting',
    resumeKey: 'sid:stage:waiting',
  }), true);
});

test('shouldAutoResumeStage：闸门与防重入', () => {
  const base = {
    autoMode: true,
    frontierStage: 'character_design',
    stageStatus: 'waiting',
    resumeKey: 'sid:stage:waiting',
  };
  // 非自动 / 无前沿阶段 / 锁住 / 非停点状态
  assert.equal(shouldAutoResumeStage({ ...base, autoMode: false }), false);
  assert.equal(shouldAutoResumeStage({ ...base, frontierStage: '' }), false);
  assert.equal(shouldAutoResumeStage({ ...base, locked: true }), false);
  for (const stageStatus of ['running', 'error', 'stopped', 'pending', 'idle']) {
    assert.equal(shouldAutoResumeStage({ ...base, stageStatus }), false, `不应续跑: ${stageStatus}`);
  }
  // 执行链/运行态/轮询占用中
  assert.equal(shouldAutoResumeStage({ ...base, isRunning: true }), false);
  assert.equal(shouldAutoResumeStage({ ...base, chainRunning: true }), false);
  // 同一停点已尝试（失败重试防死循环）
  assert.equal(shouldAutoResumeStage({ ...base, triedKey: base.resumeKey }), false);
  // 最后一个阶段已完成：无需再 /continue
  assert.equal(shouldAutoResumeStage({ ...base, stageStatus: 'completed', isLastCompleted: true }), false);
});

test('shouldAutoResumeStage：用户停止后不得自动续跑（停止回归）', () => {
  const base = {
    autoMode: true,
    frontierStage: 'character_design',
    stageStatus: 'waiting',
    resumeKey: 'sid:stage:waiting',
  };
  assert.equal(shouldAutoResumeStage({ ...base, userStopped: true }), false);
  // 停止后即使后端回落到 completed / 换停点也不得续跑
  assert.equal(shouldAutoResumeStage({ ...base, userStopped: true, stageStatus: 'completed' }), false);
});
