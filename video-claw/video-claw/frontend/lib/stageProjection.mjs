/**
 * 会话恢复与后续阶段投影的纯函数，供 WorkflowPanel 与 node:test 共用。
 *
 * 恢复停点顺序固定为：URL target → 后端 current_stage → 运行中 → 最后完成。
 * 不得把第一个 waiting 阶段当作停点：分镜完成后下游视频阶段可能因占位条目
 * 处于 waiting，但它尚未被用户确认执行。
 */

export function selectResumeStage({
  targetStage = null,
  currentStage = null,
  runningStage = null,
  lastCompleted = null,
  stageOrder = [],
} = {}) {
  const known = stage => Boolean(stage) && stageOrder.includes(stage);
  if (known(targetStage)) return targetStage;
  if (known(currentStage)) return currentStage;
  if (known(runningStage)) return runningStage;
  if (known(lastCompleted)) return lastCompleted;
  return stageOrder[0] || null;
}

/**
 * 后续阶段是否“真正执行过”：只有 running/completed/error 算已执行；
 * pending/waiting/stopped 是未执行或可重做的中间态。
 */
export function deriveDownstreamStage({
  stageOrder = [],
  activeStage = null,
  stageStates = {},
} = {}) {
  const index = stageOrder.indexOf(activeStage);
  if (index < 0) return null;
  return (
    stageOrder.slice(index + 1).find(stage => {
      const status = stageStates[stage]?.status;
      return status === 'running' || status === 'completed' || status === 'error';
    }) || null
  );
}
