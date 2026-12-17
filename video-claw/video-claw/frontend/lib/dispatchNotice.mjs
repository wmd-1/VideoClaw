export const DISPATCH_CONGESTION_TEXT = '视频资源拥堵，请稍后再试';
export const DISPATCH_CONFIG_GUIDANCE = '暂无就绪的视频生成模型，请稍后刷新重试';

/**
 * 视频资源池提示的纯函数判定，顺序必须与规格一致：
 * 1. 调度停用/停摆 -> 拥堵；
 * 2. 存在可派发池 -> 不提示（即使另一个池 busy）；
 * 3. 没有可派发池且（视频阶段或至少一个池 busy）-> 拥堵；
 * 4. 其余（非视频阶段且无 busy 池）-> 配置引导。
 */
export function deriveDispatchNotice({
  dispatchStopped = false,
  dispatchEnabled = true,
  profiles = [],
  activeStage = null,
} = {}) {
  if (dispatchStopped || !dispatchEnabled) return DISPATCH_CONGESTION_TEXT;
  const list = Array.isArray(profiles) ? profiles : [];
  if (list.some((profile) => profile && profile.dispatchable === true)) return '';
  const hasBusy = list.some((profile) => profile && profile.state === 'busy');
  // 池本身 ready 但因探针暂不可派发时属于临时拥堵，不能误导成“暂无就绪模型”。
  const hasReadyBlocked = list.some((profile) => profile && profile.state === 'ready');
  if (activeStage === 'video_generation' || hasBusy || hasReadyBlocked) {
    return DISPATCH_CONGESTION_TEXT;
  }
  return DISPATCH_CONFIG_GUIDANCE;
}
