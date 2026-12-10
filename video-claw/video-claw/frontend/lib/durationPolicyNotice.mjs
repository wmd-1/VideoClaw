/**
 * 剧本页时长按钮的完成提示：必须以后端阶段终态为准。
 * 失败（status=error 或 error 非空）不得提示完成；等待确认（waiting/reconfirm）必须提示用户去确认。
 */
export function resolveDurationPolicyNotice({ status, error, reconfirm } = {}) {
  if (status === 'error' || error) {
    const message = typeof error === 'string' && error ? error : '请重试';
    return { kind: 'error', text: `修改失败：${message}` };
  }
  if (status === 'waiting' || reconfirm) {
    return { kind: 'confirm', text: '需要确认手改冲突：请在剧本修订入口确认后应用' };
  }
  return { kind: 'done', text: '已完成，时长提示已更新' };
}
