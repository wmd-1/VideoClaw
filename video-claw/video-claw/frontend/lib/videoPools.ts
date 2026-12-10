/** 视频资源池只读 API 类型（后端 /api/video/profiles）。 */
import { apiFetch } from '@/lib/identityGuard';

export interface VideoPoolObservation {
  state: string;
  observed_at?: number;
  coverage?: string;
  stale?: boolean;
}

export interface VideoProfile {
  id: string;
  name?: string;
  revision?: number;
  enabled: boolean;
  state: 'ready' | 'busy' | 'not_ready' | string;
  dispatchable?: boolean;
  contracts: string[];
  instances: string[];
  missing?: Array<{ field: string; code: string }>;
  blocking_reasons?: string[];
  observation?: VideoPoolObservation;
  queued_jobs?: number;
  inflight_jobs?: number;
  access_modes?: Record<string, string>;
}

export interface VideoProfilesPayload {
  dispatch_enabled: boolean;
  dispatch_stopped?: boolean;
  draining_profiles?: string[];
  draining_instances?: string[];
  config_revision: string;
  profiles_file?: string;
  has_default_recommendation: boolean;
  recommendation_reason: string;
  max_active_video_users?: number;
  max_active_sessions_per_user?: number;
  active_video_users?: number;
  current_user_active?: boolean;
  video_gate_blocked?: boolean;
  current_user_active_sessions?: number;
  current_session_active?: boolean;
  per_user_session_blocked?: boolean;
  profiles: VideoProfile[];
}

export async function fetchVideoProfiles(sessionId?: string): Promise<VideoProfilesPayload> {
  const query = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : '';
  const resp = await apiFetch(`/api/video/profiles${query}`);
  if (!resp.ok) {
    throw new Error('读取视频资源池失败');
  }
  return resp.json();
}


export interface VideoJobView {
  job_id: string;
  state: string;
  dispatch_phase?: string;
  error_detail?: unknown;
  source_kind?: string;
  record_id?: string | null;
}

export async function fetchVideoJob(jobId: string): Promise<VideoJobView> {
  const resp = await apiFetch(`/api/video/jobs/${jobId}`);
  if (!resp.ok) throw new Error('读取视频作业失败');
  return resp.json();
}
