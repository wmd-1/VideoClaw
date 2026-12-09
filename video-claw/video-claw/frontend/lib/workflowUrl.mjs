/**
 * 工作流 URL 查询参数拼装：保留 User 等外部参数，只重写 session/stage。
 * 纯函数，供 Next 页面与 Node 测试共用。
 */
export function buildWorkflowUrl(currentSearch, sessionId, stage) {
  const params = new URLSearchParams(currentSearch || '');
  params.delete('session');
  params.delete('stage');
  if (sessionId) {
    params.set('session', sessionId);
    if (stage) params.set('stage', stage);
  }
  const query = params.toString();
  return query ? `/?${query}` : '/';
}

/** 阶段执行的流式接口路径（prompt_rewrite 等阶段共用）。 */
export function buildStageExecutePath(sessionId, stage) {
  return `/api/project/${encodeURIComponent(sessionId)}/execute/${encodeURIComponent(stage)}`;
}

/** 跳转到其他页面时保留引导写入的 User 参数（不携带 session/stage）。 */
export function withPreservedUser(href, currentSearch) {
  const [path, query = ''] = String(href || '').split('?');
  const current = new URLSearchParams(currentSearch || '');
  const params = new URLSearchParams(query);
  for (const key of ['User', 'user']) {
    const value = current.get(key);
    if (value && !params.has(key)) params.set(key, value);
  }
  const next = params.toString();
  return next ? `${path}?${next}` : path;
}
