import { Navigate, useNavigate, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { factTablesApi } from '@/api/factTables'
import { PageContainer } from '@/components/primitives/page-container'
import { PageSkeleton, QueryErrorState, RefreshFailedNotice } from '@/components/states'
import { useProjectDataSources } from '@/hooks/useProjectDataSources'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { useCanWriteProject } from '@/lib/permissions'
import { factTableKey } from '@/lib/queryKeys'
import type { DataSource } from '@/types'
import { FactTableReadView } from '../FactTableReadView'
import { FactTableForm } from './FactTableFormView'

const EMPTY_DATA_SOURCES: DataSource[] = []

/**
 * Route wrapper: loads the data the form needs (data sources, and — when
 * editing — the fact table itself) and renders the form full-page. Reached via
 * `/p/:slug/metrics/fact-tables/new` and
 * `/p/:slug/metrics/fact-tables/:factTableId/edit` (fact tables are a tab under
 * Metrics), so closing returns to the Fact tables tab.
 */
export function FactTableEditPage() {
  const { slug, factTableId } = useParams<{ slug: string; factTableId?: string }>()
  const canWrite = useCanWriteProject()
  const navigate = useNavigate()
  const isNew = !factTableId

  const goBack = () => navigate(projectPath(currentOrgSlug(), slug, '/metrics/fact-tables'))

  // Only the sources this project may use: the server refuses a fact table
  // bound to another project's warehouse.
  const dataSourcesQuery = useProjectDataSources()
  const factTableQuery = useQuery({
    queryKey: factTableKey(slug, factTableId),
    queryFn: () => factTablesApi.get(slug!, factTableId!),
    enabled: !!slug && !!factTableId,
  })

  // "New fact table" has nothing for a viewer to read (#237).
  if (!canWrite && isNew && slug) return <Navigate to={projectPath(currentOrgSlug(), slug, '/metrics/fact-tables')} replace />

  // A deleted or unknown fact table is "not found" with the way back; only a
  // real failure keeps the retry (#237). Only while there is nothing to show: a
  // failed refresh must not take an open draft away.
  const noDataSourceList = dataSourcesQuery.isError && dataSourcesQuery.data === undefined
  if (noDataSourceList || factTableQuery.isLoadingError) {
    return (
      <PageContainer width="narrow">
        <QueryErrorState
          error={factTableQuery.isLoadingError ? factTableQuery.error : dataSourcesQuery.error}
          title={isNew ? 'Could not load data sources' : 'Could not load this fact table'}
          onRetry={() => {
            void Promise.all([
              dataSourcesQuery.refetch(),
              ...(factTableId ? [factTableQuery.refetch()] : []),
            ])
          }}
          notFound={{
            title: 'Fact table not found',
            back: { to: projectPath(currentOrgSlug(), slug, '/metrics/fact-tables'), label: 'Back to fact tables' },
          }}
        />
      </PageContainer>
    )
  }

  const isLoading = dataSourcesQuery.isLoading || (!isNew && factTableQuery.isLoading)
  if (isLoading || !slug) {
    return (
      <PageContainer width="narrow">
        <PageSkeleton variant="form" label={isNew ? 'Loading fact table editor…' : 'Loading fact table…'} />
      </PageContainer>
    )
  }

  // A viewer reads the definition; a disabled form is not a read view.
  if (!canWrite && factTableQuery.data) {
    return (
      <FactTableReadView
        slug={slug}
        factTable={factTableQuery.data}
        dataSources={dataSourcesQuery.data ?? EMPTY_DATA_SOURCES}
        onClose={goBack}
      />
    )
  }

  return (
    <FactTableForm
      key={factTableQuery.data?.id ?? 'new'}
      slug={slug}
      factTable={factTableQuery.data ?? null}
      dataSources={dataSourcesQuery.data ?? EMPTY_DATA_SOURCES}
      onClose={goBack}
      notice={
        <RefreshFailedNotice queries={[factTableQuery]} what="this fact table" className="mb-[18px]" />
      }
    />
  )
}

export default FactTableEditPage
