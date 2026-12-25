import { Button } from '@/components/ui/button'
import type { DataSource, MetricDefinitionDetailResponse, MetricScanInterval } from '@/types'
import { EventCompositionFields } from '../EventCompositionFields'
import { FactDefinitionFields } from '../FactDefinitionFields'
import { SeriesPreviewCard } from '../SeriesPreviewCard'
import { SqlDefinitionFields } from '../SqlDefinitionFields'
import { TemplateGallery } from '../TemplateGallery'
import type { MetricTemplate } from '../metricTemplates'
import type { FactComposition, MetricDraft } from '../metricDraft'
import type { SqlPreviewRun } from '../sqlPreview'
import type { FieldErrors } from '@/lib/fieldErrors'
import type { useFactTableDetails } from '../useFactTableDetails'
import type { buildDefinitionPayload } from '../metricPayload'
import { savedSqlQueryOf } from './metricFormHelpers'
import { DefinitionChangeNotice } from './MetricKindSection'

interface MetricTemplateBannerProps {
  isNew: boolean
  showTemplates: boolean
  pickedTemplate: MetricTemplate | null
  onPickTemplate: (template: MetricTemplate) => void
  onShowTemplates: (show: boolean) => void
}

export function MetricTemplateBanner({
  isNew,
  showTemplates,
  pickedTemplate,
  onPickTemplate,
  onShowTemplates,
}: MetricTemplateBannerProps) {
  if (!isNew) return null
  if (showTemplates) {
    return <TemplateGallery onPick={onPickTemplate} onSkip={() => onShowTemplates(false)} />
  }
  // The gallery stays one click away once dismissed, whether a
  // template was picked or the author started from scratch.
  return (
    <div
      className="mb-[18px] flex flex-wrap items-center gap-x-2 gap-y-1 rounded-card border px-4 py-2 text-body-sm border-border bg-bg-sunken text-fg-secondary"
    >
      {pickedTemplate ? (
        <span role="status">
          Started from{' '}
          <strong className="font-semibold text-fg">
            {pickedTemplate.label}
          </strong>
        </span>
      ) : (
        <span>Not sure where to begin?</span>
      )}
      <Button type="button" variant="ghost" size="xs" onClick={() => onShowTemplates(true)}>
        {pickedTemplate ? 'Change template' : 'Browse templates'}
      </Button>
    </div>
  )
}

interface MetricDefinitionSectionProps {
  slug: string
  metric: MetricDefinitionDetailResponse | null
  draft: MetricDraft
  fieldErrors: FieldErrors
  canWrite: boolean
  definitionChanged: boolean
  dataSources: DataSource[]
  dataSourcesError?: unknown
  onRetryDataSources?: () => void
  onDataSourceChange: (value: string) => void
  onIntervalChange: (next: MetricScanInterval) => void
  clearedReplayChunk: MetricScanInterval | null
  schemaTables: Parameters<typeof SqlDefinitionFields>[0]['schemaTables']
  sqlColumns: string[]
  onPreviewSettled: (run: SqlPreviewRun) => void
  facts: ReturnType<typeof useFactTableDetails>
  onFactCompositionChange: (next: FactComposition) => void
  onEventCompositionPatch: (next: Partial<MetricDraft>) => void
  onPatch: (patch: Partial<MetricDraft>) => void
  seriesRequest: Exclude<ReturnType<typeof buildDefinitionPayload>, { kind: 'sql' }> | null
}

export function MetricDefinitionSection({
  slug,
  metric,
  draft,
  fieldErrors,
  canWrite,
  definitionChanged,
  dataSources,
  dataSourcesError,
  onRetryDataSources,
  onDataSourceChange,
  onIntervalChange,
  clearedReplayChunk,
  schemaTables,
  sqlColumns,
  onPreviewSettled,
  facts,
  onFactCompositionChange,
  onEventCompositionPatch,
  onPatch,
  seriesRequest,
}: MetricDefinitionSectionProps) {
  return (
    <>
      {definitionChanged && <DefinitionChangeNotice />}

      {draft.kind === 'sql' && (
        <SqlDefinitionFields
          slug={slug}
          savedQuery={savedSqlQueryOf(metric)}
          draft={draft}
          patch={onPatch}
          errors={fieldErrors}
          canWrite={canWrite}
          dataSources={dataSources}
          dataSourcesError={dataSourcesError}
          onRetryDataSources={onRetryDataSources}
          onDataSourceChange={onDataSourceChange}
          onIntervalChange={onIntervalChange}
          clearedReplayChunk={clearedReplayChunk}
          schemaTables={schemaTables}
          columnSuggestions={sqlColumns}
          onPreviewSettled={onPreviewSettled}
        />
      )}
      {draft.kind === 'fact' && (
        <FactDefinitionFields
          slug={slug}
          draft={draft}
          patch={onPatch}
          errors={fieldErrors}
          facts={facts}
          onIntervalChange={onIntervalChange}
          onFactCompositionChange={onFactCompositionChange}
          clearedReplayChunk={clearedReplayChunk}
        />
      )}
      {draft.kind === 'event_composition' && (
        <EventCompositionFields
          slug={slug}
          draft={draft}
          patch={onEventCompositionPatch}
          errors={fieldErrors}
          disabled={!canWrite}
        />
      )}
      {/* The chart SQL metrics get from their Query card, for the two
          kinds with no query of their own. */}
      {seriesRequest && (
        <SeriesPreviewCard
          slug={slug}
          draft={draft}
          request={seriesRequest}
          canWrite={canWrite}
        />
      )}
    </>
  )
}
