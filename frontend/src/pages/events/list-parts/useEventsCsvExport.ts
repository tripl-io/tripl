import { useCallback, useState } from 'react'
import { toast } from 'sonner'
import { getErrorMessage } from '@/lib/utils'
import type { EventListItem } from '@/types'
import {
  buildEventsCsvColumns,
  downloadCsv,
  eventsCsvFilename,
  toCsv,
} from '../eventsCsv'

type CsvColumnsInput = Parameters<typeof buildEventsCsvColumns>[0]

// CSV of the WHOLE filtered view, not just the pages scrolled so far: the
// catalog runs to thousands of events and the only previous way out of it was
// a "soon" badge. Server filters + sort come from the same
// paging helper "select all matching" uses; the per-column field/meta filters
// are client-side, so they are re-applied to the fetched rows here.
export function useEventsCsvExport({
  slug,
  activeTab,
  activeTypeName,
  eventTypesById,
  usersById,
  fieldDefsById,
  fieldColumns,
  metaFields,
  hideStatus,
  hideReviewed,
  hideTags,
  hideLastSeen,
  hideOwner,
  eventsQuery,
  applyColumnFilters,
  fetchAllMatching,
}: Omit<CsvColumnsInput, 'activeTypeName'> & {
  slug: string | undefined
  activeTab: string
  activeTypeName: string | null
  eventsQuery: { isSuccess: boolean; isPlaceholderData: boolean }
  applyColumnFilters: (rows: EventListItem[]) => EventListItem[]
  fetchAllMatching: () => Promise<EventListItem[]>
}) {
  const [isExporting, setIsExporting] = useState(false)
  // The sweep only knows there is anything to fetch from the loaded `total`,
  // which is 0 during the cold load and — under `placeholderData: prev` — still
  // the *previous* filters' count while a filter change is in flight. Exporting
  // in either window wrote a header-only file that reads exactly like "nothing
  // matched", so the action waits for a page that belongs to these filters.
  const canExportCsv = eventsQuery.isSuccess && !eventsQuery.isPlaceholderData
  const handleExportCsv = useCallback(() => {
    if (!slug || isExporting || !canExportCsv) return
    void (async () => {
      setIsExporting(true)
      try {
        const rows = applyColumnFilters(await fetchAllMatching())
        // Never hand back a header-only file: an empty CSV is indistinguishable
        // from a broken export, so say which of the two this is.
        if (rows.length === 0) {
          toast.info('No events match the current filters — nothing to export.')
          return
        }
        const columns = buildEventsCsvColumns({
          activeTypeName,
          eventTypesById,
          usersById,
          fieldDefsById,
          fieldColumns,
          metaFields,
          hideStatus,
          hideReviewed,
          hideTags,
          hideLastSeen,
          hideOwner,
        })
        downloadCsv(eventsCsvFilename(slug, activeTab), toCsv(columns, rows))
      } catch (error) {
        // Same hole as the id sweep: an ApiError here reaches no query cache and
        // no error boundary, so without this the item flips back to "Export CSV"
        // with no file and no message — read as "nothing matched".
        toast.error(`Could not export CSV — ${getErrorMessage(error)}`)
      } finally {
        setIsExporting(false)
      }
    })()
  }, [
    activeTab,
    activeTypeName,
    applyColumnFilters,
    canExportCsv,
    eventTypesById,
    fetchAllMatching,
    fieldColumns,
    fieldDefsById,
    hideLastSeen,
    hideOwner,
    hideReviewed,
    hideStatus,
    hideTags,
    isExporting,
    metaFields,
    slug,
    usersById,
  ])

  return { isExporting, canExportCsv, handleExportCsv }
}
