import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildSendPlan,
  groupPendingByLogin,
  planRetry,
  sanitizeTextForLog,
  sanitizeUrlForLog,
  splitEntriesByBytes,
} from '../lib/clientLogBatch.mjs';

test('单批不超过后端 50 条上限：100 条典型日志切成至少 2 批', () => {
  const entries = Array.from({ length: 100 }, (_, index) => ({
    level: 'info',
    event: 'page_view',
    message: `entry-${index}`,
    url: '/',
  }));
  const batches = splitEntriesByBytes(entries, 48 * 1024);
  assert.ok(batches.length >= 2);
  for (const batch of batches) {
    assert.ok(batch.length <= 50, `batch has ${batch.length} entries`);
  }
  assert.equal(batches.reduce((sum, batch) => sum + batch.length, 0), 100);
});

test('字节与条数双维度：小消息也按条数切分', () => {
  const entries = Array.from({ length: 51 }, (_, index) => ({ message: `m${index}` }));
  const batches = splitEntriesByBytes(entries, 1024 * 1024);
  assert.deepEqual(
    batches.map((batch) => batch.length),
    [50, 1],
  );
});

test('按事件产生时的登录名分组，跨身份不串号', () => {
  const pending = [
    { entry: { message: 'a1' }, attempts: 0, login: 'alice' },
    { entry: { message: 'b1' }, attempts: 0, login: 'bob' },
    { entry: { message: 'a2' }, attempts: 0, login: 'alice' },
    { entry: { message: 'n1' }, attempts: 0, login: '' },
  ];
  const groups = groupPendingByLogin(pending);
  assert.deepEqual(
    groups.map((group) => [group.login, group.items.map((item) => item.entry.message)]),
    [
      ['alice', ['a1', 'a2']],
      ['bob', ['b1']],
      ['', ['n1']],
    ],
  );
});

test('重试计划有上限：超过次数丢弃，未达标递增', () => {
  const retried = planRetry(
    [
      { entry: {}, attempts: 0 },
      { entry: {}, attempts: 1 },
      { entry: {}, attempts: 2 },
    ],
    2,
  );
  assert.deepEqual(retried.map((item) => item.attempts), [1, 2]);
});

test('发送计划：同身份单头、跨身份分开、每批 ≤50 且 items 与 entries 对齐', () => {
  const pending = [
    ...Array.from({ length: 60 }, (_, index) => ({
      entry: { message: `a-${index}`, url: '/' },
      attempts: 0,
      login: 'alice',
    })),
    { entry: { message: 'b-0', url: '/' }, attempts: 0, login: 'bob' },
  ];
  const plan = buildSendPlan(pending, 48 * 1024, 50);
  assert.deepEqual(plan.map((group) => group.login), ['alice', 'bob']);
  assert.deepEqual(plan[0].batches.map((batch) => batch.entries.length), [50, 10]);
  assert.equal(plan[1].batches.length, 1);
  // items 与 entries 按序对齐，重入队不会串位
  assert.equal(plan[0].batches[0].items[0].entry.message, 'a-0');
  assert.equal(plan[0].batches[1].items[0].entry.message, 'a-50');
  assert.equal(plan[1].batches[0].items[0].entry.message, 'b-0');
});

test('错误文本脱敏：message/stack 与裸 query 中的 URL 参数只保留 session/stage', () => {
  const text = sanitizeTextForLog(
    'Failed https://10.0.0.5:3500/Bocom_Video_Generation/space?User=alice&session=1793&token=s3cret at app.js:1:2 \n' +
      'request /api/project/1/status?User=bob&token=t \n' +
      'retry ?User=carol&token=u&session=42',
  );
  assert.ok(text.includes('/Bocom_Video_Generation/space?session=1793'));
  assert.ok(text.includes('/api/project/1/status'));
  assert.ok(text.includes('?session=42'));
  assert.ok(!text.includes('User='));
  assert.ok(!text.includes('token='));
});

test('按字节分批：CJK 长消息不会超过单批上限', () => {
  // 240 个中文字符约 720 字节；30 条 > 5KB，验证按字节而不是按条数切
  const entries = Array.from({ length: 30 }, (_, index) => ({
    message: '汉'.repeat(240) + index,
  }));
  const maxBytes = 5 * 1024;
  const batches = splitEntriesByBytes(entries, maxBytes);
  assert.ok(batches.length > 1);
  const total = batches.reduce((sum, batch) => sum + batch.length, 0);
  assert.equal(total, entries.length);
  for (const batch of batches) {
    const size = Buffer.byteLength(JSON.stringify({ entries: batch }), 'utf8');
    assert.ok(size <= maxBytes, `batch too large: ${size}`);
  }
});

test('单条超限时仍单独成批，不丢条目', () => {
  const entries = [{ message: 'x'.repeat(700), tag: 'huge' }, { message: 'ok' }];
  const batches = splitEntriesByBytes(entries, 512);
  assert.equal(batches.length, 2);
  assert.equal(batches[0][0].tag, 'huge');
  assert.equal(batches[1][0].message, 'ok');
});

test('空列表返回零批', () => {
  assert.deepEqual(splitEntriesByBytes([], 1024), []);
});

test('URL 脱敏：只保留 path 与 session/stage', () => {
  assert.equal(
    sanitizeUrlForLog('/Bocom_Video_Generation/space?User=alice&session=1793&stage=script_generation&token=secret'),
    '/Bocom_Video_Generation/space?session=1793&stage=script_generation',
  );
  assert.equal(
    sanitizeUrlForLog('http://10.0.0.5:3500/code/result/video/a.mp4?sig=xyz'),
    '/code/result/video/a.mp4',
  );
  assert.equal(sanitizeUrlForLog('/api/project/start'), '/api/project/start');
  assert.equal(sanitizeUrlForLog(''), '');
});
