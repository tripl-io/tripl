import { api } from './client'
import type {
  AnomalyScopeOverrideList,
  AnomalySettingsDryRunJob,
  AnomalySettingsDryRunRequest,
  AnomalySettingsDryRunSignalPage,
  ProjectAnomalySettings,
} from '../types'

export interface DryRunSignalParams {
  change: 'appeared' | 'disappeared'
  verdict?: string
  scope_type?: string
  planned?: boolean
  cursor?: string
  limit?: number
}

export const anomalySettingsApi = {
  get: (slug: string) =>
    api.get<ProjectAnomalySettings>(`/projects/${slug}/anomaly-settings`),

  update: (
    slug: string,
    data: Partial<{
      anomaly_detection_enabled: boolean
      detect_project_total: boolean
      detect_event_types: boolean
      detect_events: boolean
      detect_metrics: boolean
      baseline_window_buckets: number
      min_history_buckets: number
      sigma_threshold: number
      min_expected_count: number
      recent_signal_window_hours: number
      anomaly_ingestion_settling_minutes: number
      holiday_country: string | null
    }>,
  ) => api.patch<ProjectAnomalySettings>(`/projects/${slug}/anomaly-settings`, data),

  /** Country codes a holiday calendar can be set to. */
  holidayCountries: (slug: string) =>
    api.get<string[]>(`/projects/${slug}/anomaly-settings/holiday-countries`),

  listScopeOverrides: (slug: string) =>
    api.get<AnomalyScopeOverrideList>(`/projects/${slug}/anomaly-settings/scope-overrides`),

  /** Undo one false-positive ratchet — the scope returns to the project setting. */
  deleteScopeOverride: (slug: string, overrideId: string) =>
    api.del<void>(`/projects/${slug}/anomaly-settings/scope-overrides/${overrideId}`),

  /** Score the last weeks under the saved and the draft settings; nothing is saved or sent. */
  startDryRun: (slug: string, data: AnomalySettingsDryRunRequest) =>
    api.post<AnomalySettingsDryRunJob>(`/projects/${slug}/anomaly-settings/dry-runs`, data),

  getDryRun: (slug: string, jobId: string) =>
    api.get<AnomalySettingsDryRunJob>(`/projects/${slug}/anomaly-settings/dry-runs/${jobId}`),

  listDryRunSignals: (slug: string, jobId: string, params: DryRunSignalParams) => {
    const query = new URLSearchParams({ change: params.change })
    if (params.verdict) query.set('verdict', params.verdict)
    if (params.scope_type) query.set('scope_type', params.scope_type)
    if (params.planned !== undefined) query.set('planned', String(params.planned))
    if (params.cursor) query.set('cursor', params.cursor)
    if (params.limit) query.set('limit', String(params.limit))
    return api.get<AnomalySettingsDryRunSignalPage>(
      `/projects/${slug}/anomaly-settings/dry-runs/${jobId}/signals?${query.toString()}`,
    )
  },

  cancelDryRun: (slug: string, jobId: string) =>
    api.post<AnomalySettingsDryRunJob>(
      `/projects/${slug}/anomaly-settings/dry-runs/${jobId}/cancel`,
      {},
    ),
}
