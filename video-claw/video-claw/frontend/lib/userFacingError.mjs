/**
 * 普通用户可见的错误展示文案。
 *
 * 原始错误信息（模型名、供应商、协议与内部配置细节等）只保留在管理员视图与
 * 后端日志 / 持久化数据中；面向普通成员统一展示中性文案。
 * 管理员视图原样返回，便于排障。
 */
export const USER_ERROR_FALLBACK = '生成服务暂不可用，请稍后重试或联系管理员';
export const USER_ITEM_ERROR_FALLBACK = '该条目执行失败，请稍后重试或联系管理员';

/**
 * 模型/协议/内部配置特征：命中说明文本可能包含具体模型信息。
 * 只用于业务操作类错误的判定（非命中保留原文）；生成类错误直接全量脱敏。
 */
const MODEL_DETAIL_PATTERN = new RegExp(
  [
    'minimax',
    '\\bh3\\b',
    'qwen',
    'deepseek',
    'gemini',
    'gpt',
    'claude',
    'kling',
    '\\bwan\\d',
    'seedance',
    '\\bveo\\b',
    '\\bsora\\b',
    '\\bflux\\b',
    'pika',
    'vllm',
    'sglang',
    'openai',
    'dashscope',
    '\\bt2va\\b',
    '\\bfl2va\\b',
    '\\bref2va\\b',
    '\\bl2va\\b',
    '\\bi2va\\b',
    'capabilities\\.',
    'api[_-]?key',
    'base_url',
    'request_model',
    '供应商',
    '未注册',
    '模型\\s*[A-Za-z0-9][A-Za-z0-9_./-]*',
    '\\bmodel\\s+[A-Za-z0-9]',
    '\\bmodel\\s*[=:]',
  ].join('|'),
  'i',
);

export function hasModelDetail(message) {
  const text = message == null ? '' : String(message);
  return text ? MODEL_DETAIL_PATTERN.test(text) : false;
}

/**
 * 生成类错误（阶段执行、条目生成、运行摘要、自动优化记录等）：
 * 普通成员一律展示中性文案；管理员原样返回。
 */
export function userVisibleError(message, isAdmin, fallback = USER_ERROR_FALLBACK) {
  if (isAdmin) {
    return message == null ? '' : String(message);
  }
  const text = message == null ? '' : String(message).trim();
  return text ? fallback : '';
}

/**
 * 业务操作类错误（保存 / 字段校验 / 人物重解析 / 时长策略 / 质检应用等）：
 * 普通成员仅在文本命中模型/协议/内部配置特征时替换为中性文案，其余保留原文便于定位问题；
 * 管理员始终原样返回。
 */
export function userVisibleOperationError(message, isAdmin, fallback = USER_ERROR_FALLBACK) {
  if (isAdmin) {
    return message == null ? '' : String(message);
  }
  const text = message == null ? '' : String(message);
  if (!text.trim()) return '';
  return hasModelDetail(text) ? fallback : text;
}
