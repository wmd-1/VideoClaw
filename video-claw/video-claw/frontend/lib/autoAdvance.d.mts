export function isAutoContinueStatus(status: string | null | undefined): boolean;

export type AutoAdvanceAction = 'manual' | 'continue' | 'poll' | 'stop';

export function decideAutoAdvance(input?: {
  autoMode?: boolean;
  status?: string | null;
}): AutoAdvanceAction;

export interface AutoResumeInput {
  autoMode?: boolean;
  frontierStage?: string;
  stageStatus?: string | null;
  isRunning?: boolean;
  chainRunning?: boolean;
  locked?: boolean;
  userStopped?: boolean;
  triedKey?: string;
  resumeKey?: string;
  isLastCompleted?: boolean;
}

export function shouldAutoResumeStage(input?: AutoResumeInput): boolean;
