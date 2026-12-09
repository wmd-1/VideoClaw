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
}

export function deriveDownstreamStage(input?: DownstreamStageInput): string | null;
