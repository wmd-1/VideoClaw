export function buildWorkflowUrl(
  currentSearch: string,
  sessionId: string | null,
  stage?: string | null,
): string;

export function withPreservedUser(href: string, currentSearch: string): string;

export function buildStageExecutePath(sessionId: string, stage: string): string;
