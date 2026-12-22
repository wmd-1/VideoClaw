export interface StageItemProgress {
  done: number;
  total: number;
  failed?: number;
}

export interface StageProgressContext {
  scriptArtifact?: unknown;
  storyboardArtifact?: unknown;
  referenceArtifact?: unknown;
  videoMode?: string;
}

export function computeStageItemProgress(
  stageId: string,
  artifact: unknown,
  context?: StageProgressContext,
): StageItemProgress | null;
