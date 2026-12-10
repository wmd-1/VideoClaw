import test from 'node:test';
import assert from 'node:assert/strict';

import {
  ClientLogSendError,
  createClientLogSender,
  shouldRetryClientLog,
} from '../lib/clientLogSender.mjs';

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

function makeSender(overrides = {}) {
  const calls = [];
  const handles = [];
  const sender = createClientLogSender({
    send: async (entries, login) => {
      calls.push({ login, messages: entries.map((entry) => entry.message) });
    },
    setTimer: (fn, delayMs) => {
      const handle = { fn, delayMs, cleared: false };
      handles.push(handle);
      return handle;
    },
    clearTimer: (handle) => {
      if (handle) handle.cleared = true;
    },
    now: () => 1000,
    ...overrides,
  });
  return { sender, calls, handles };
}

test('身份快照：同一批次内按事件产生时的 login 分组、单头发送', async () => {
  const { sender, calls } = makeSender();
  sender.enqueue({ message: 'a1' }, 'alice');
  sender.enqueue({ message: 'a2' }, 'alice');
  sender.enqueue({ message: 'b1' }, 'bob');
  sender.enqueue({ message: 'n1' }, '');
  sender.flush();
  await tick();
  assert.deepEqual(calls, [
    { login: 'alice', messages: ['a1', 'a2'] },
    { login: 'bob', messages: ['b1'] },
    { login: '', messages: ['n1'] },
  ]);
  assert.equal(sender.pending(), 0);
});

test('100 条同身份：发送计划按 50 条/批拆分', async () => {
  const { sender, calls } = makeSender({ flushBatch: 1000 });
  const entries = Array.from({ length: 100 }, (_, index) => ({ message: `m${index}` }));
  for (const entry of entries) sender.enqueue(entry, 'alice');
  sender.flush();
  await tick();
  assert.deepEqual(calls.map((call) => call.messages.length), [50, 50]);
});

test('重试策略：4xx（含 413/422/429/其他）不重试，5xx 与网络异常重试', () => {
  for (const status of [400, 401, 404, 409, 413, 422, 429]) {
    assert.equal(shouldRetryClientLog(new ClientLogSendError(status)), false, `status ${status}`);
  }
  for (const status of [500, 502, 503]) {
    assert.equal(shouldRetryClientLog(new ClientLogSendError(status)), true, `status ${status}`);
  }
  assert.equal(shouldRetryClientLog(new TypeError('network down')), true);
});

test('状态机默认策略：429 不重试、503 重试一次', async () => {
  let sends429 = 0;
  const sender429 = createClientLogSender({
    send: async () => {
      sends429 += 1;
      throw new ClientLogSendError(429);
    },
    setTimer: () => 1,
    clearTimer: () => {},
    now: () => 1000,
    flushBatch: 1000,
  });
  sender429.enqueue({ message: 'x' }, 'alice');
  sender429.flush();
  await tick();
  assert.equal(sends429, 1);
  assert.equal(sender429.pending(), 0);

  let sends503 = 0;
  const sender503 = createClientLogSender({
    send: async () => {
      sends503 += 1;
      if (sends503 < 2) throw new ClientLogSendError(503);
    },
    setTimer: () => 1,
    clearTimer: () => {},
    now: () => 1000,
    flushBatch: 1000,
  });
  sender503.enqueue({ message: 'y' }, 'alice');
  sender503.flush();
  await tick();
  assert.equal(sends503, 1);
  assert.equal(sender503.pending(), 1);
  sender503.flush();
  await tick();
  assert.equal(sends503, 2);
  assert.equal(sender503.pending(), 0);
});

test('重试使用独立 4000ms 定时：已有 2000ms 普通 timer 会被清除', async () => {
  const handles = [];
  let rejectSend;
  const sender = createClientLogSender({
    send: () => new Promise((_, reject) => {
      rejectSend = reject;
    }),
    setTimer: (fn, delayMs) => {
      const handle = { fn, delayMs, cleared: false };
      handles.push(handle);
      return handle;
    },
    clearTimer: (handle) => {
      if (handle) handle.cleared = true;
    },
    now: () => 1000,
    flushBatch: 1000,
  });
  sender.enqueue({ message: 'x' }, 'alice'); // timer#1: 2000ms
  sender.flush(); // 清除 timer#1，send 挂起
  sender.enqueue({ message: 'y' }, 'alice'); // timer#2: 2000ms
  rejectSend(new TypeError('network down')); // 异步失败 → requeue
  await tick();
  const active = handles.filter((handle) => !handle.cleared);
  assert.equal(handles[0].cleared, true);
  assert.equal(handles[1].cleared, true);
  assert.equal(active.length, 1);
  assert.equal(active[0].delayMs, 4000);
});

test('重试等待期新日志入队不会把 4000ms 退避缩短为 2000ms', async () => {
  const handles = [];
  let attempts = 0;
  const sender = createClientLogSender({
    send: async () => {
      attempts += 1;
      if (attempts === 1) throw new TypeError('network down');
    },
    setTimer: (fn, delayMs) => {
      const handle = { fn, delayMs, cleared: false };
      handles.push(handle);
      return handle;
    },
    clearTimer: (handle) => {
      if (handle) handle.cleared = true;
    },
    now: () => 1000,
    flushBatch: 1000,
  });
  sender.enqueue({ message: 'a' }, 'alice'); // timer#1: 2000ms
  sender.flush(); // 清除 timer#1，send 首次失败
  await tick(); // requeue → timer#2: 4000ms，进入退避等待
  assert.equal(handles.at(-1).delayMs, 4000);
  const before = handles.length;
  sender.enqueue({ message: 'b' }, 'alice'); // 退避期内新日志只入队，不得新增/缩短 timer
  assert.equal(handles.length, before);
  assert.equal(handles[1].cleared, false);
  handles[1].fn(); // retry 到期：新日志与重试条目一起 flush
  await tick();
  assert.equal(attempts, 2);
  assert.equal(sender.pending(), 0);
});

test('持续失败：最多重试 maxRetries 次后丢弃（总尝试次数 = 重试上限 + 1）', async () => {
  let attempts = 0;
  const { sender } = makeSender({
    send: async () => {
      attempts += 1;
      throw new TypeError('network down');
    },
  });
  sender.enqueue({ message: 'x' }, 'alice');
  for (let round = 0; round < 4; round += 1) {
    sender.flush();
    await tick();
  }
  assert.equal(attempts, 3);
  assert.equal(sender.pending(), 0);
});
