export interface StageProjectionInput {
  targetStage?: string | null;
  currentStage?: string | null;
  runningStage?: string | null;
  lastCompleted?: string | null;
  stageOrder?: string[];
}

export function selectResumeStage(input?: StageProjectionInput): string | null;

export interface DownstreamStageInput {
  stageOrder?: string[];
  activeStage?: string | null;
  stageStates?: Record<string, { status?: string } | undefined>;
  /** 后端当前停点（正在执行或等待确认的阶段）；其后的阶段不算已推进 */
  currentStage?: string | null;
}

export function deriveDownstreamStage(input?: DownstreamStageInput): string | null;

export interface StageAccessInput {
  stageOrder?: string[];
  stage?: string | null;
  currentStage?: string | null;
}

export function isStageAccessible(input?: StageAccessInput): boolean;

export interface FrontierStageInput {
  stageOrder?: string[];
  allStageOrder?: string[];
  currentStage?: string | null;
  stageStates?: Record<string, { status?: string } | undefined>;
}

export function deriveFrontierStage(input?: FrontierStageInput): string | null;

export interface BackendCurrentStageInput {
  backendStage?: string | null;
  pendingFrontier?: { from: string; to: string } | null;
  allStageOrder?: string[];
}

export interface PendingFrontierOwner {
  sid: string | null;
  gen: number;
}

export function isPendingFrontierOwned(
  pendingFrontier: ({ from: string; to: string } & PendingFrontierOwner) | null | undefined,
  owner: PendingFrontierOwner | null | undefined,
): boolean;

export interface BackendCurrentStageResult {
  stage: string | null;
  keepPending: boolean;
}

export function resolveBackendCurrentStage(input?: BackendCurrentStageInput): BackendCurrentStageResult;

export interface ClampStageInput {
  stage?: string | null;
  currentStage?: string | null;
  stageOrder?: string[];
}

export function clampStageToFrontier(input?: ClampStageInput): string | null;
