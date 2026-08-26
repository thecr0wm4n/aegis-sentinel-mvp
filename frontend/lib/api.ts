// lib/api.ts — Typed API client for the AEGIS FastAPI bridge

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"

async function apiFetch<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...options?.headers },
    ...options,
  })
  if (!res.ok) {
    const text = await res.text().catch(() => "unknown error")
    throw new Error(`API ${res.status}: ${text}`)
  }
  return res.json() as Promise<T>
}

// ── Types ─────────────────────────────────────────────────────────────────────

export interface QueueItem {
  packet_id: string
  reflection_outcome: "CONFIRMED" | "AMBIGUOUS" | "RESOLUTION_FAILED" | "UNKNOWN"
  trusted: boolean
  confidence: number
}

export interface QueueResponse {
  items: QueueItem[]
  total: number
}

export interface AnomalyDetail {
  account_id?: string
  column_flagged?: string
  expected_value?: unknown
  actual_value?: unknown
  delta?: unknown
  severity?: string
}

export interface SuspectNode {
  node_id: string
  role?: string
  execution_logic?: string
  metadata?: {
    governance_tags?: { data_sensitivity?: string; regulatory_scope?: string }
    routing_tripwires?: { escalate_if_null?: boolean; unrecognized_value_action?: string }
    business_context?: Record<string, string>
  }
}

export interface GatekeeperEnrichment {
  tripwire_hit: boolean
  tripwire_reason?: string
  precedent_found: boolean
  precedent_text?: string
  ambiguity_detected: boolean
  reproduced_by_nodes: string[]
}

export interface VerificationQA {
  question_id?: string
  domain?: string
  question?: string
  answer?: string
  answer_source?: string
}

export interface ConsistencySample {
  sample_index: number
  verdict?: string
  confidence: number
  deviation_note?: string
}

export interface CalibratedConfidence {
  agreement_rate: number
  critique_adjustment: number
  final_calibrated_confidence: number
  justification?: string
}

export interface CrossCheckResult {
  tier: number
  model_id?: string
  verdict?: string
  agrees: boolean
}

export interface PDJParticipant {
  verdict?: string
  confidence: number
  argument?: string
  key_points: string[]
}

export interface PDJDebate {
  prosecutor?: PDJParticipant
  defender?: PDJParticipant
  judge?: PDJParticipant
}

export interface VerdictOut {
  packet_id: string
  reflection_outcome: string
  trusted: boolean
  lambda_threshold: number
  calibrated_confidence?: CalibratedConfidence
  hypothesis?: Record<string, unknown>
  verification_qa: VerificationQA[]
  consistency_samples: ConsistencySample[]
  cross_check_results: CrossCheckResult[]
  pdj_debate?: PDJDebate
  processing_notes: string[]
}

export interface EvidencePacketOut {
  packet_id: string
  anomaly?: AnomalyDetail
  suspect_trace: SuspectNode[]
  gatekeeper_enrichment?: GatekeeperEnrichment
  gatekeeper_reason?: string
}

export interface PacketDetailResponse {
  verdict: VerdictOut
  packet: EvidencePacketOut
  legacy_row?: Record<string, unknown>
}

export interface SimulateResponse {
  success: boolean
  value?: unknown
  error?: string
}

export interface ConflictCheckResponse {
  has_conflict: boolean
  conflict_reason: string
}

export interface ResolutionResponse {
  success: boolean
  message: string
  new_lambda?: number
}

export interface CalibrationBin {
  bin_center: number
  mean_confidence: number
  mean_accuracy: number
  count: number
}

export interface TimelinePoint {
  timestamp: string
  confidence: number
  outcome: string
  synthetic: boolean
}

export interface TradeoffPoint {
  lam: number
  auto_rate: number
  risk_leakage: number
}

export interface ConfidenceHistBin {
  bin_start: number
  bin_end: number
  auto_approved: number
  human_review: number
}

export interface DashboardStats {
  total: number
  confirmed: number
  ambiguous: number
  failed: number
  avg_confidence: number
  avg_processing_time: number
  ece: number
  tier2_rate: number
  avg_crosschecks: number
  current_lambda: number
  n_real: number
  n_synthetic: number
  calibration_bins: CalibrationBin[]
  simulator_metrics: Record<string, number>
  automation_rate: number
  risk_leakage: number
  hours_saved: number
  cost_saved: number
  timeline_points: TimelinePoint[]
  tradeoff_curve: TradeoffPoint[]
  confidence_histogram: ConfidenceHistBin[]
}

export interface StageBRowResult {
  packet_id: string
  outcome: string
  confidence: number
  trusted: boolean
  lambda_applied: number
  tiers_used: string
  processing_time: number
  error?: string
}

// ── API functions ─────────────────────────────────────────────────────────────

export const api = {
  // Workspace
  getQueue: (): Promise<QueueResponse> => apiFetch("/api/workspace/queue"),
  getPacket: (id: string): Promise<PacketDetailResponse> => apiFetch(`/api/workspace/${id}`),

  // Sandbox
  simulate: (body: { execution_logic: string; legacy_row: Record<string, unknown>; column_flagged: string }): Promise<SimulateResponse> =>
    apiFetch("/api/sandbox/simulate", { method: "POST", body: JSON.stringify(body) }),

  // Resolution
  checkConflict: (body: { proposed_correction: string; execution_logic: string }): Promise<ConflictCheckResponse> =>
    apiFetch("/api/resolution/check-conflict", { method: "POST", body: JSON.stringify(body) }),
  confirm: (body: { packet_id: string; reviewer_name: string }): Promise<ResolutionResponse> =>
    apiFetch("/api/resolution/confirm", { method: "POST", body: JSON.stringify(body) }),
  override: (body: { packet_id: string; reviewer_name: string; correction_text: string; execution_logic: string }): Promise<ResolutionResponse> =>
    apiFetch("/api/resolution/override", { method: "POST", body: JSON.stringify(body) }),

  // Dashboard
  getDashboardStats: (lambdaPreview?: number): Promise<DashboardStats> =>
    apiFetch(`/api/dashboard/stats${lambdaPreview !== undefined ? `?lambda_preview=${lambdaPreview}` : ""}`),
  updateLambda: (new_lambda: number): Promise<{ success: boolean; new_lambda: number; message: string }> =>
    apiFetch("/api/dashboard/lambda", { method: "PATCH", body: JSON.stringify({ new_lambda }) }),

  // Pipeline
  getQueueStats: (): Promise<Record<string, number>> => apiFetch("/api/pipeline/queue-stats"),
  getPipelineResults: (): Promise<{ rows: Record<string, unknown>[]; total: number }> =>
    apiFetch("/api/pipeline/results"),
  injectTestPackets: (): Promise<{ success: boolean; count: number; error?: string }> =>
    apiFetch("/api/pipeline/inject-test-packets", { method: "POST" }),
  resetStageB: (): Promise<{ success: boolean; message: string }> =>
    apiFetch("/api/pipeline/reset-stage-b", { method: "POST" }),
}

// SSE helper for pipeline streaming (stages 1-5)
export function streamPipeline(
  body: { n_accounts: number; seed?: number; bugs: string[] },
  onEvent: (event: string, data: unknown) => void,
  onDone: () => void,
  onError: (e: Error) => void
): () => void {
  const ctrl = new AbortController()

  fetch(`${API_BASE}/api/pipeline/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: ctrl.signal,
  })
    .then(async (res) => {
      const reader = res.body!.getReader()
      const decoder = new TextDecoder()
      let buf = ""
      while (true) {
        const { done, value } = await reader.read()
        if (done) { onDone(); break }
        buf += decoder.decode(value, { stream: true })
        const parts = buf.split("\n\n")
        buf = parts.pop() ?? ""
        for (const part of parts) {
          const lines = part.split("\n")
          let ev = "message"
          let dt = ""
          for (const l of lines) {
            if (l.startsWith("event: ")) ev = l.slice(7)
            if (l.startsWith("data: ")) dt = l.slice(6)
          }
          if (dt) {
            try { onEvent(ev, JSON.parse(dt)) } catch { onEvent(ev, dt) }
          }
        }
      }
    })
    .catch((e) => { if (e.name !== "AbortError") onError(e) })

  return () => ctrl.abort()
}

// SSE helper for Stage B streaming
export function streamStageB(
  body: { limit: number; done_pids?: string[]; force_fresh?: boolean },
  onEvent: (event: string, data: unknown) => void,
  onDone: () => void,
  onError: (e: Error) => void
): () => void {
  const ctrl = new AbortController()

  fetch(`${API_BASE}/api/pipeline/run-stage-b`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: ctrl.signal,
  })
    .then(async (res) => {
      const reader = res.body!.getReader()
      const decoder = new TextDecoder()
      let buf = ""
      while (true) {
        const { done, value } = await reader.read()
        if (done) { onDone(); break }
        buf += decoder.decode(value, { stream: true })
        const parts = buf.split("\n\n")
        buf = parts.pop() ?? ""
        for (const part of parts) {
          const lines = part.split("\n")
          let ev = "message"
          let dt = ""
          for (const l of lines) {
            if (l.startsWith("event: ")) ev = l.slice(7)
            if (l.startsWith("data: ")) dt = l.slice(6)
          }
          if (dt) {
            try { onEvent(ev, JSON.parse(dt)) } catch { onEvent(ev, dt) }
          }
        }
      }
    })
    .catch((e) => { if (e.name !== "AbortError") onError(e) })

  return () => ctrl.abort()
}
