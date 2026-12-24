import { Navigate, useLocation, useNavigate, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { metricsCatalogApi } from '@/api/metricsCatalog'
import { PageContainer } from '@/components/primitives/page-container'
import { PageSkeleton, QueryErrorState, RefreshFailedNotice } from '@/components/states'
import { useProjectDataSources } from '@/hooks/useProjectDataSources'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { getMetricMonitoringPath } from '@/lib/monitoring'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { useCanWriteProject } from '@/lib/permissions'
import { metricDefinitionKey } from '@/lib/queryKeys'
import type { DataSource } from '@/types'
import { MetricForm } from './MetricFormView'

const EMPTY_DATA_SOURCES: DataSource[] = []

/**
 * Route wrapper: loads what MetricForm needs (data sources, and — when editing
 * — the metric itself) and renders the form full-page. Reached via
 * `/p/:slug/metrics/new` and `/p/:slug/metrics/:metricId/edit`.
 *
 * Only the metric itself blocks the editor. Events are searched by the picker
 * that needs them, and a failed data-source list is shown in the SQL Source
 * card: a fact or event metric does not need it, so it must not lock the whole
 * editor out.
 */
export function MetricEditPage() {
  const { slug, metricId } = useParams<{ slug: string; metricId?: string }>()
  const canWrite = useCanWriteProject()
  const navigate = useNavigate()
  const location = useLocation()
  const isNew = !metricId

  // Back to wherever the editor was opened from — the catalog, or the metric's
  // own drilldown — and to the catalog when it was opened directly.
  const goBack = () => {
    if (location.key !== 'default') navigate(-1)
    else navigate(projectPath(currentOrgSlug(), slug, '/metrics'))
  }
  const onSaved = (savedId: string, created: boolean) => {
    // Replace the create route: Back from the new metric must not reopen an
    // empty "New metric" form.
    if (created) navigate(getMetricMonitoringPath(slug!, savedId), { replace: true })
    else goBack()
  }

  // Only the sources this project may use: the server refuses a SQL metric
  // bound to another project's warehouse. A failure is rendered inline in the
  // SQL Source card.
  const dataSourcesQuery = useProjectDataSources({ meta: SILENT_ERROR_META })
  const metricQuery = useQuery({
    queryKey: metricDefinitionKey(slug, metricId ?? 'new'),
    queryFn: () => metricsCatalogApi.get(slug!, metricId!),
    enabled: !!slug && !!metricId,
  })

  // A viewer reads a metric on its drilldown, whose Definition card is the
  // read view; the editor showed them a disabled form with live borders,
  // required stars and author hints instead (#237). "New metric" has
  // nothing to read, so it goes back to the catalog.
  if (!canWrite && slug) {
    return (
      <Navigate
        to={metricId ? getMetricMonitoringPath(slug, metricId) : projectPath(currentOrgSlug(), slug, '/metrics')}
        replace
      />
    )
  }

  // A deleted or unknown metric is "not found" with the way back, not a red
  // card offering a retry that can never succeed (#237). Only while there is no
  // metric to show: a failed refresh must not take an open draft away.
  if (metricQuery.isLoadingError) {
    return (
      <PageContainer width="narrow">
        <QueryErrorState
          error={metricQuery.error}
          title="Could not load this metric"
          onRetry={() => void metricQuery.refetch()}
          notFound={{
            title: 'Metric not found',
            back: { to: projectPath(currentOrgSlug(), slug, '/metrics'), label: 'Back to metrics' },
          }}
        />
      </PageContainer>
    )
  }

  // Data sources still block while LOADING: a SQL metric opened before its
  // source's option exists would paint the select blank. The form's shape
  // while it does, not a centred "Loading…" (#237).
  const isLoading = dataSourcesQuery.isLoading || (!isNew && metricQuery.isLoading)
  if (isLoading || !slug) {
    return (
      <PageContainer width="narrow">
        <PageSkeleton variant="form" label={isNew ? 'Loading metric editor…' : 'Loading metric…'} />
      </PageContainer>
    )
  }

  return (
    <MetricForm
      key={metricQuery.data?.id ?? 'new'}
      slug={slug}
      metric={metricQuery.data ?? null}
      dataSources={dataSourcesQuery.data ?? EMPTY_DATA_SOURCES}
      dataSourcesError={dataSourcesQuery.error ?? undefined}
      onRetryDataSources={() => void dataSourcesQuery.refetch()}
      onClose={goBack}
      onBack={() => navigate(projectPath(currentOrgSlug(), slug, '/metrics'))}
      onSaved={onSaved}
      notice={
        <RefreshFailedNotice queries={[metricQuery]} what="this metric" className="mb-[18px]" />
      }
    />
  )
}

export default MetricEditPage
