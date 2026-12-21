// 普通用户错误展示脱敏：生成类错误全量脱敏；业务操作类错误仅在命中模型/协议特征时脱敏，其余保留原文
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  USER_ERROR_FALLBACK,
  USER_ITEM_ERROR_FALLBACK,
  hasModelDetail,
  userVisibleError,
  userVisibleOperationError,
} from '../lib/userFacingError.mjs';

test('生成类错误·普通用户：非空原文替换为中性文案，不泄露模型/协议/内部细节', () => {
  const raw = '模型 MiniMaxAI/MiniMax-H3 未注册（capabilities.tasks 合法取值 t2va/fl2va/ref2va）';
  const visible = userVisibleError(raw, false);
  assert.equal(visible, USER_ERROR_FALLBACK);
  assert.ok(!visible.includes('MiniMax'));
  assert.ok(!visible.includes('H3'));
  assert.ok(!visible.includes('t2va'));
  assert.ok(!visible.includes('capabilities.tasks'));
});

test('生成类错误·普通用户：条目级错误可使用专用 fallback', () => {
  assert.equal(
    userVisibleError('调用 http://inference.local/v1 失败：model not found', false, USER_ITEM_ERROR_FALLBACK),
    USER_ITEM_ERROR_FALLBACK,
  );
});

test('生成类错误·普通用户：空值/空白保持空字符串（不凭空渲染错误）', () => {
  assert.equal(userVisibleError('', false), '');
  assert.equal(userVisibleError('   ', false), '');
  assert.equal(userVisibleError(null, false), '');
  assert.equal(userVisibleError(undefined, false), '');
});

test('生成类错误·管理员：原样返回原文（含空白/非字符串）', () => {
  const raw = '模型 MiniMaxAI/MiniMax-H3 调用失败';
  assert.equal(userVisibleError(raw, true), raw);
  assert.equal(userVisibleError('', true), '');
  assert.equal(userVisibleError(null, true), '');
  assert.equal(userVisibleError(502, true), '502');
});

test('中性文案常量本身不含模型/协议关键词', () => {
  for (const text of [USER_ERROR_FALLBACK, USER_ITEM_ERROR_FALLBACK]) {
    assert.ok(!/minimax|h3|t2va|fl2va|ref2va|capabilities/i.test(text));
  }
});

test('业务操作类错误·普通用户：非模型业务错误保留原文（不过度脱敏）', () => {
  const cases = [
    '目标时长需在 5-120 秒之间',
    '保存目标失败',
    '保存时长策略失败',
    '字段校验失败：episode_title 不能为空',
    '仅失败或已停止的人物/场景更新可重试',
    '人物/场景重解析超时，请稍后重试',
    '缺少人物/场景重解析所需的大模型配置',
    '角色 char_01 未选择',
    '角色 char_01 文件已丢失（用于本条目的首帧）',
  ];
  for (const raw of cases) {
    assert.equal(userVisibleOperationError(raw, false), raw, `不应脱敏非模型错误: ${raw}`);
    assert.equal(hasModelDetail(raw), false, `不应判定为敏感: ${raw}`);
  }
});

test('业务操作类错误·普通用户：命中模型/协议/配置特征时替换为中性文案', () => {
  const cases = [
    '模型 MiniMaxAI/MiniMax-H3 未注册（capabilities.tasks 支持 t2va/fl2va/ref2va）',
    '模型 m3 调用失败：timeout',
    '调用失败: model m3 not found',
    'model=MiniMax-H3 返回 400',
    '供应商 local-video 缺少 base_url',
    '供应商 sglang 的 API Key 未配置（SGLANG_API_KEY）',
    '缺少人物/场景重解析所需的大模型配置：模型 pika-h3-flex-30051 不可用',
  ];
  for (const raw of cases) {
    const visible = userVisibleOperationError(raw, false);
    assert.equal(visible, USER_ERROR_FALLBACK, `应脱敏含模型信息的错误: ${raw}`);
    assert.equal(hasModelDetail(raw), true, `应判定为敏感: ${raw}`);
  }
});

test('业务操作类错误·管理员：始终原样返回', () => {
  const raw = '模型 MiniMaxAI/MiniMax-H3 未注册';
  assert.equal(userVisibleOperationError(raw, true), raw);
  assert.equal(userVisibleOperationError('', true), '');
  assert.equal(userVisibleOperationError(null, true), '');
});

test('业务操作类错误·普通用户：空值/空白保持空字符串', () => {
  assert.equal(userVisibleOperationError('', false), '');
  assert.equal(userVisibleOperationError('   ', false), '');
  assert.equal(userVisibleOperationError(null, false), '');
  assert.equal(userVisibleOperationError(undefined, false), '');
});
