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
 *
 * currentStage 是后端记录的当前停点（正在执行或等待确认的阶段）：
 * 停点之后的阶段尚未被用户确认进入，即使残留 completed/error 也不得算作已推进。
 * 不传 currentStage 时退化为只按状态判断（兼容旧调用与单测）。
 */
export function deriveDownstreamStage({
  stageOrder = [],
  activeStage = null,
  stageStates = {},
  currentStage = null,
} = {}) {
  const index = stageOrder.indexOf(activeStage);
  if (index < 0) return null;
  const frontier = stageOrder.indexOf(currentStage);
  return (
    stageOrder.slice(index + 1).find((stage, offset) => {
      if (frontier >= 0 && index + 1 + offset > frontier) return false;
      const status = stageStates[stage]?.status;
      return status === 'running' || status === 'completed' || status === 'error';
    }) || null
  );
}

/**
 * 阶段是否可进入：停点及其之前的阶段可进入，停点之后的阶段必须等待
 * 用户在当前阶段点“确认并进入下一步”。currentStage 未知时按 fail-closed 处理，
 * 只放行第一个启用阶段；调用方应优先传入 deriveFrontierStage 的结果。
 */
export function isStageAccessible({
  stageOrder = [],
  stage = null,
  currentStage = null,
} = {}) {
  const index = stageOrder.indexOf(stage);
  if (index < 0) return false;
  const frontier = stageOrder.indexOf(currentStage);
  if (frontier < 0) return index === 0;
  return index <= frontier;
}

/**
 * 把后端 current_stage 归一成前端可用的解锁前沿。
 *
 * - 停点在启用列表内：直接使用；
 * - 停点是被关闭的可选阶段：回落到它在全量顺序中的前一个启用阶段；
 * - 停点为 init/null/未知：优先运行阶段，其次最早未完成的启用阶段，
 *   全部完成时取最后一个启用阶段（工作流已走完，不应把全部阶段锁死）。
 *
 * 载入中的短暂窗口由调用方用 sessionLoading 守卫，不依赖本函数放行。
 */
export function deriveFrontierStage({
  stageOrder = [],
  allStageOrder = stageOrder,
  currentStage = null,
  stageStates = {},
} = {}) {
  if (!Array.isArray(stageOrder) || stageOrder.length === 0) return null;
  if (currentStage && stageOrder.includes(currentStage)) return currentStage;
  if (currentStage && allStageOrder.includes(currentStage)) {
    const index = allStageOrder.indexOf(currentStage);
    for (let i = index - 1; i >= 0; i -= 1) {
      if (stageOrder.includes(allStageOrder[i])) return allStageOrder[i];
    }
    return stageOrder[0];
  }
  const running = stageOrder.find(stage => stageStates[stage]?.status === 'running');
  if (running) return running;
  const incomplete = stageOrder.find(stage => {
    const status = stageStates[stage]?.status;
    return status !== 'completed' && status !== 'session_completed';
  });
  return incomplete || stageOrder[stageOrder.length - 1];
}

/**
 * 判断乐观前沿标记是否属于当前会话令牌。
 * 标记必须带 sid/gen，避免会话 A 的迟到响应写入/清除会话 B 的标记。
 */
export function isPendingFrontierOwned(pendingFrontier, owner) {
  return Boolean(
    pendingFrontier
    && owner
    && pendingFrontier.sid === owner.sid
    && pendingFrontier.gen === owner.gen,
  );
}

/**
 * 决定一次后端 current_stage 快照是否要覆盖前端乐观前沿。
 *
 * `/continue` 成功后后端仍把 current_stage 停在刚确认阶段，而前端已经把停点推进到
 * next_stage。在 next_stage 真正启动前，任何 resync/poll 读到 from 都必须保留乐观前沿；
 * 一旦后端停点前移到 to/更远、回退到更早阶段或重置为 null，就以后端为准并清除标记。
 */
export function resolveBackendCurrentStage({
  backendStage = null,
  pendingFrontier = null,
  allStageOrder = [],
} = {}) {
  const normalized = backendStage && allStageOrder.includes(backendStage) ? backendStage : null;
  if (pendingFrontier && normalized === pendingFrontier.from) {
    return { stage: pendingFrontier.to, keepPending: true };
  }
  return { stage: normalized, keepPending: false };
}

/**
 * 把要展示的阶段夹到已确认停点：URL 指向停点之后的阶段时回落到 currentStage，
 * 避免刷新/深链把用户直接带进尚未解锁的下游阶段。
 * currentStage 未知时按 fail-closed 回落到第一个启用阶段；不在启用列表的阶段
 * 保持原样，交给 StageDisabledNotice 呈现。
 */
export function clampStageToFrontier({
  stage = null,
  currentStage = null,
  stageOrder = [],
} = {}) {
  const index = stageOrder.indexOf(stage);
  if (index < 0) return stage;
  const frontier = stageOrder.indexOf(currentStage);
  if (frontier < 0) return stageOrder[0] || stage;
  return index > frontier ? currentStage : stage;
}
