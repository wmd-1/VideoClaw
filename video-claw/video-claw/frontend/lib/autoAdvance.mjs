/**
 * 自动托管 / 一键生成下可自动确认并推进的后端阶段状态。
 *
 * - completed / session_completed：阶段执行完成，自动确认进入下一阶段；
 * - waiting：阶段执行完成、停在等待确认的停点，自动模式下自动确认；
 * - reconfirm：上游输入变更后的重新确认停点，自动模式下自动接受并继续。
 *
 * 后端 /continue 仍会做产物完整性、缺失输入与失败条目门控；被拒绝时调用方
 * MUST 停止自动链并提示用户处理（不得跳过失败强行推进）。
 */
export function isAutoContinueStatus(status) {
  return (
    status === 'completed'
    || status === 'session_completed'
    || status === 'waiting'
    || status === 'reconfirm'
  );
}

/**
 * 自动模式下的阶段推进决策（供两条自动链共用）：
 * - 'manual'：非自动模式，按手动停点逻辑处理；
 * - 'continue'：自动确认并进入下一步（completed/session_completed/waiting/reconfirm）；
 * - 'poll'：仍在执行，交给轮询；轮询落到终态后由响应式续跑接管；
 * - 'stop'：失败/停止/未开始等不可自动推进状态，停链等待用户处理。
 */
export function decideAutoAdvance({ autoMode = false, status = null } = {}) {
  if (!autoMode) return 'manual';
  if (status === 'running') return 'poll';
  if (isAutoContinueStatus(status)) return 'continue';
  return 'stop';
}

/**
 * 自动托管 / 一键生成：当前前沿阶段停在确认停点且无执行链时是否应自动续跑。
 * 该判断统一用于：自动链结束、轮询终态回填、流中断同步、切换自动托管开关。
 * - userStopped：用户点击「停止」或自动续跑被后端拒绝后置真，阻止自动续跑撤销用户意图；
 * - 同一停点（sid:stage:status）自动尝试失败后（triedKey 相同）不重复触发，避免死循环；
 *   阶段状态离开 waiting/completed（重新执行/编辑）后由调用方清除 triedKey。
 */
export function shouldAutoResumeStage({
  autoMode = false,
  frontierStage = '',
  stageStatus = null,
  isRunning = false,
  chainRunning = false,
  locked = false,
  userStopped = false,
  triedKey = '',
  resumeKey = '',
  isLastCompleted = false,
} = {}) {
  if (!autoMode || !frontierStage) return false;
  if (userStopped) return false;
  if (isRunning || chainRunning || locked) return false;
  if (stageStatus !== 'waiting' && stageStatus !== 'completed') return false;
  if (isLastCompleted) return false;
  if (resumeKey && triedKey === resumeKey) return false;
  return true;
}
