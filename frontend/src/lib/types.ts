// Wire types for docs/rebuild/API.md. Keep in step with that file.

export type Strip =
  | 'healthy'
  | 'broken'
  | 'investigating'
  | 'awaiting_approval'
  | 'fixing'
  | 'fixed'
  | 'failed'
  | 'idle';

export type TestbedId = 'voting' | 'boutique';

export interface ServiceInfo {
  name: string;
  language: string;
  breakable: boolean;
}

export interface TestbedInfo {
  id: TestbedId;
  name: string;
  summary: string;
  services: ServiceInfo[];
  approx_memory_mb: number;
  approx_start_s: number;
}

export interface ProgressStep {
  step: string;
  status: 'pending' | 'running' | 'done' | 'failed' | string;
  detail: string;
  at: number;
}

export interface ServiceState {
  name: string;
  state: string;
  health: string;
  restarts: number;
}

export interface TestbedState {
  active: TestbedId | null;
  phase: string;
  progress: ProgressStep[];
  services: ServiceState[];
  app_url: string | null;
  results_url: string | null;
}

export interface Status {
  services_online: boolean;
  offline_message: string | null;
  llm_configured: boolean;
  strip: Strip;
  testbeds: TestbedInfo[];
  testbed: TestbedState | null;
  session: { held: boolean; mine: boolean; seconds_left: number };
  active_run_id: string | null;
  caps: { demos_left_today: number; model_calls_left_today: number };
}

export type RunStatus =
  | 'breaking'
  | 'broken'
  | 'detecting'
  | 'investigating'
  | 'diagnosing'
  | 'fixing'
  | 'testing'
  | 'awaiting_approval'
  | 'applying'
  | 'verifying'
  | 'fixed'
  | 'failed'
  | 'rejected'
  | 'cancelled';

export interface RunSummary {
  id: string;
  testbed_id: TestbedId;
  status: RunStatus;
  strip: Strip;
  attempt: number;
  outcome: string | null;
  created_at: string;
  ended_at: string | null;
  duration_s: number | null;
  model_calls: number;
  headline: string | null;
}

export interface ProbeStep {
  name: string;
  ok: boolean;
  status: number | null;
  latency_ms: number | null;
  detail: string;
}

export interface Probe {
  ok: boolean;
  at: number;
  steps: ProbeStep[];
}

export interface Evidence {
  id: string;
  summary: string;
  source: string;
}

export interface Diagnosis {
  root_cause: string;
  service: string;
  file: string;
  explanation: string;
  confidence: 'high' | 'medium' | 'low' | 'unknown';
  evidence: Evidence[];
}

export interface Patch {
  summary: string;
  diff: string;
  files: string[];
}

export interface TestResult {
  ok: boolean;
  build_ok: boolean;
  probe_before: Probe | null;
  probe_after: Probe | null;
  tests: { name: string; ok: boolean; detail: string }[];
  reproduced: boolean;
}

export interface Stage {
  name: string;
  label: string;
  started_at: string | null;
  ended_at: string | null;
  duration_s: number | null;
}

export interface RunDetail extends RunSummary {
  stages: Stage[];
  diagnosis: Diagnosis | null;
  patch: Patch | null;
  test_result: TestResult | null;
  verification: { ok: boolean; probe_after: Probe | null; rolled_back: boolean } | null;
  error: string | null;
  app_url: string | null;
}

export interface Report extends RunDetail {
  broken: {
    service: string;
    file: string;
    fault_type: string;
    description: string;
    diff: string;
    method: 'llm' | 'mutation';
  } | null;
  found: { service: string; file: string; root_cause: string } | null;
  match: { service: boolean; file: boolean } | null;
  hidden_reason: string | null;
}

export interface RunEvent {
  seq: number;
  at: string;
  agent: string;
  kind: string;
  title: string;
  message: string;
  detail: Record<string, unknown>;
}

export interface EventsResponse {
  events: RunEvent[];
  status: RunStatus;
  strip: Strip;
}

export interface LogEvent extends RunEvent {
  id: number;
  run_id: string;
}

export interface Samples {
  samples: { at: number; ok: boolean; latency_ms: number | null; failed: string[] }[];
  markers: { at: number; label: 'Broken' | 'Detected' | 'Approved' | 'Fixed' | string }[];
}

export interface Analytics {
  totals: {
    runs: number;
    fixed: number;
    failed: number;
    rejected: number;
    fix_rate: number | null;
    mttd_s: number | null;
    mttr_s: number | null;
  };
  by_testbed: { testbed_id: string; runs: number; fixed: number }[];
  by_fault: { fault_type: string; broken: number; fixed: number }[];
  stage_durations: { stage: string; mean_s: number }[];
  recent: {
    id: string;
    created_at: string;
    status: RunStatus;
    duration_s: number | null;
    model_calls: number;
    steps: number;
  }[];
}

export const TERMINAL: ReadonlySet<RunStatus> = new Set(['fixed', 'failed', 'rejected', 'cancelled']);
