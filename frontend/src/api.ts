export type StateKind = 'RUN' | 'STOP' | 'BREAK' | 'NO_SIGNAL'
export type Category = 'BREAKDOWN' | 'CHANGEOVER' | 'MATERIAL_WAIT' | 'OTHER'
export type Downtime = {
  breakdown_seconds: number; changeover_seconds: number; material_wait_seconds: number
  other_seconds: number; unresolved_seconds: number; total_seconds: number
}
export type ShiftSummary = {
  shift_id: string
  source_shift_id: string
  machine_id: string
  product: string
  start_at: string
  end_at: string
  coverage_percent: string | null
}
export type ShiftDetail = ShiftSummary & {
  time: {
    shift_seconds: number; planned_seconds: number; run_seconds: number; stop_seconds: number
    break_seconds: number; unknown_seconds: number; observed_seconds: number
  }
  standard: { ideal_cycle_s: string; active_cavities: number }
  production: {
    target_good: number; produced: number; good: number; rejected: number; shortfall: number | null
    plan_completion_percent?: string | null
  }
  metrics: { oee_percent: string | null; availability_percent: string | null; performance_percent: string | null; quality_percent: string | null }
  losses: {
    theoretical_parts: string; availability_parts: string; performance_parts: string
    quality_parts: string; total_gap_from_theoretical_parts: string
  }
  warnings: string[]
  downtime_by_reason?: Downtime
}
export type Interval = { state_interval_id: string; record_id: string; kind: StateKind; start_at: string; end_at: string; duration_seconds: number; event_id: string | null }
export type Stop = { event_id: string; shift_id: string; state_record_id: string; start_at: string; end_at: string; duration_seconds: number }
export type Evidence = {
  evidence_id: string; kind: 'CONTROLLER_MESSAGE' | 'SUPERVISOR_NOTE'; text: string
  message_at: string | null; start_at: string | null; end_at: string | null; matched_stop_count: number
}
export type StopDetail = Stop & {
  evidence: Evidence[]
  current_decision?: { category: Category; comment: string | null } | null
  decision_version?: number
  latest_analysis?: Analysis | null
  latest_demo_analysis?: Analysis | null
}
export type Analysis = {
  analysis_id: string
  status: 'SUGGESTED' | 'NEEDS_REVIEW' | 'PROVIDER_UNAVAILABLE' | 'INVALID_RESPONSE'
  result_origin: 'MODEL' | 'SYSTEM'
  suggested_category: Category | null
  explanation: string | null
  cited_evidence?: { evidence_id: string; kind: string; text: string }[]
  evidence_ids: string[]
  model: string | null
  analyzed_at: string
  prompt_version: string
  error_code: string | null
  reused?: boolean
}

const apiOrigin = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/+$/, '')

export class ApiError extends Error {
  constructor(readonly status: number) {
    super(status === 401 ? 'Срок действия доступа истёк или токен недействителен.'
      : status === 403 ? 'Для этого действия нужны права мастера.'
      : status === 404 ? 'Запись отсутствует или недоступна.'
      : 'Сервис недоступен. Попробуйте загрузить данные ещё раз.')
  }
}

export async function request<T>(path: string, token: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (token) headers.set('Authorization', 'Bearer ' + token)
  const response = await fetch(apiOrigin + '/api/v1' + path, { ...options, headers })
  if (!response.ok) throw new ApiError(response.status)
  return response.json() as Promise<T>
}

export type HistoricalMetrics = ShiftDetail['metrics'] & { scope: 'WHOLE_SHIFT' | 'OBSERVED_WINDOW'; full_shift_oee_percent: string | null }
export type HistoricalShift = ShiftDetail & {
  metrics: HistoricalMetrics
  production: ShiftDetail['production'] & { reject_rate_percent: string | null; quality_scope: string }
  losses: ShiftDetail['losses'] & { performance_seconds: string | null; unknown_capacity_parts: string | null }
}
export type HistoryPage = {
  items: (ShiftSummary & { metrics: HistoricalMetrics; reject_rate_percent: string | null; quality_scope: string })[]
  pagination: { limit: number; offset: number; total: number }
}
export type SlowSeries = {
  start_at: string; end_at: string; first_cycle_no: number; last_cycle_no: number; cycle_count: number
  ideal_cycle_s: string; max_duration_s: number; duration_counts: Record<string, number>
  excess_seconds: string; equivalent_parts: string
}
