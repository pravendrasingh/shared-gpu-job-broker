/**
 * DTOs shared by the dashboard. They mirror the JSON returned by the
 * FastAPI backend (see backend/app/api/schemas.py).
 */

export type JobState = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';
export type Priority = 'low' | 'normal' | 'high';

export interface Job {
  id: string;
  team: string;
  gpus: number;
  est_minutes: number;
  priority: Priority;
  state: JobState;
  submitted_at: string;
  started_at: string | null;
  ended_at: string | null;
  node_id: string | null;
  /** minutes the job spent in the queue (null while queued: it grows live) */
  wait_minutes: number | null;
  /** 1-based position in the scheduler's view of the queue */
  position: number | null;
}

export interface NodeInfo {
  id: string;
  type: string;
  gpus: number;
  used_gpus: number;
  state: 'launching' | 'ready' | 'interrupting' | 'terminated' | 'failed';
  team: string | null;
  idle_minutes: number | null;
  uptime_minutes: number;
  cost_so_far: number;
  interruptible: boolean;
}

export interface TeamCost {
  team: string;
  gpu_hours: number;
  job_cost: number;
  idle_cost: number;
  total: number;
}

export interface CostReport {
  from: string;
  to: string;
  teams: TeamCost[];
  /** platform buckets: fragmentation, failed_launches, min_charge, unattributed_idle */
  platform: Record<string, number>;
  total_cost: number;
}

export interface Overview {
  clock: string;
  speed: number;
  policy: string;
  counts: {
    queued: number;
    running: number;
    succeeded: number;
    failed: number;
    cancelled: number;
  };
  nodes: { alive: number; launching: number; max: number };
  cost: { total: number; idle: number; gpu_hours: number };
}

export interface NewJob {
  team: string;
  gpus: number;
  estimated_minutes: number;
  priority: Priority;
  client_key: string;
}
