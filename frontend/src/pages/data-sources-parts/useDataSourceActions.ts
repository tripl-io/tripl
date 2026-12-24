import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { dataSourcesApi } from '@/api/dataSources'
import { dataSourceDeleteMessage, dataSourceDeleteRequireText } from '../dataSourceDelete'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { dataSourcesKey } from '@/lib/queryKeys'
import { getErrorMessage } from '@/lib/utils'
import type { ConfirmOptions } from '@/hooks/useConfirm'
import type { DataSource } from '@/types'

export function useDataSourceActions(confirm: (opts: ConfirmOptions) => Promise<boolean>) {
  const qc = useQueryClient()
  // Every source with a test in flight. One shared id let testing A then B
  // re-enable A's button mid-test, and A's finish re-enabled B's.
  const [testingIds, setTestingIds] = useState<ReadonlySet<string>>(() => new Set())

  // Delete renders its error on the card it failed for, like scan delete/run
  // failures do on the Scans page, so the global toast stays quiet.
  const deleteMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (id: string) => dataSourcesApi.del(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: dataSourcesKey() }),
  })
  const failedDeleteId = deleteMut.isError ? deleteMut.variables : undefined

  const handleDelete = async (ds: DataSource) => {
    const ok = await confirm({
      title: 'Delete data source',
      // Counts what goes with it when the list says.
      message: dataSourceDeleteMessage(ds),
      // Scans go with it, so a source in use takes its name typed first.
      requireText: dataSourceDeleteRequireText(ds),
      confirmLabel: 'Delete',
      variant: 'danger',
    })
    if (ok) deleteMut.mutate(ds.id)
  }

  const handleTest = async (id: string) => {
    setTestingIds((prev) => new Set(prev).add(id))
    try {
      const result = await dataSourcesApi.testConnection(id)
      qc.setQueryData<DataSource[] | undefined>(dataSourcesKey(), (prev) =>
        // Only the test's own fields: the rest of the row (scan counts, the
        // name) is the list's, and a test answer is not the place to refresh
        // it (F47).
        prev?.map((ds) =>
          ds.id === id
            ? {
                ...ds,
                last_test_at: result.data_source.last_test_at,
                last_test_status: result.data_source.last_test_status,
                last_test_message: result.data_source.last_test_message,
              }
            : ds,
        ),
      )
    } catch (err) {
      // HTTP failure before the backend persisted anything — reflect it locally
      // so the card shows the error instead of stale "unverified" state.
      qc.setQueryData<DataSource[] | undefined>(dataSourcesKey(), (prev) =>
        prev?.map((ds) =>
          ds.id === id
            ? {
                ...ds,
                last_test_at: new Date().toISOString(),
                last_test_status: 'failed',
                last_test_message: getErrorMessage(err),
              }
            : ds,
        ),
      )
    } finally {
      setTestingIds((prev) => {
        const next = new Set(prev)
        next.delete(id)
        return next
      })
    }
  }

  return {
    testingIds,
    handleTest,
    handleDelete,
    failedDeleteId,
    deleteError: deleteMut.error,
  }
}
