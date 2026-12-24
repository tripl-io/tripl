import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { factTablesApi } from '@/api/factTables'
import { PageContainer } from '@/components/primitives/page-container'
import { PageBackLink, PageHeader } from '@/components/primitives/page-header'
import { editPageTitle, usePageTitle } from '@/components/shell-chrome-context'
import { ReadOnlyNotice } from '@/components/states'
import { useConfirm } from '@/hooks/useConfirm'
import { useDataSourceSchema } from '@/hooks/useDataSourceSchema'
import { useRequestScope } from '@/hooks/useRequestScope'
import { useUnsavedChangesGuard } from '@/hooks/useUnsavedChangesGuard'
import { changedFields } from '@/lib/draftRebase'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { focusField, type FieldErrors } from '@/lib/fieldErrors'
import { toIdentifier } from '@/lib/identifier'
import { useCanWriteProject } from '@/lib/permissions'
import { factTablesKey, metricGeneratedSqlKey, projectFactTableKey } from '@/lib/queryKeys'
import { uid } from '@/lib/uid'
import { nextMetricColor } from '@/pages/metrics/metricDraft'
import { useDebouncedRerun } from '@/pages/metrics/useDebouncedRerun'
import type {
  DataSource,
  FactTable,
  FactTableColumn,
  FactTableCreate,
  FactTableListResponse,
  FactTablePreviewResponse,
  FactTableRowFilter,
  FactTableUpdate,
} from '@/types'
import { deleteFactTableConfirmation } from '../factTableDelete'
import {
  PREVIEW_ERROR_ID,
  QUERY_FIELDS,
  cleanRowFilters,
  introspectionKey,
  mergeIdentifierPicks,
  timestampColumnError,
  toOptions,
  typeTone,
  validateFactTable,
  type Introspection,
  type PreviewRequest,
  type RowFilterDraft,
  type SaveRequest,
} from './factTableFormHelpers'
import { FactTableColumnsSection } from './FactTableColumnsSection'
import { FactTableDetailsSection } from './FactTableDetailsSection'
import { FactTableFormFooter } from './FactTableFormFooter'
import { FactTableQuerySection } from './FactTableQuerySection'
import { FactTableRowFiltersSection } from './FactTableRowFiltersSection'

interface FactTableFormProps {
  slug: string
  factTable: FactTable | null
  dataSources: DataSource[]
  onClose: () => void
  /** Shown under the header, e.g. that the fact table could not be refreshed. */
  notice?: ReactNode
}

/**
 * Create / edit a fact table. `name` is the per-project identity and is
 * immutable after creation (the backend rejects a change), so it is read-only
 * when editing. The SQL is a full read-only SELECT/CTE; "Preview columns"
 * introspects it server-side and populates the persisted `columns` +
 * `identifier_columns`, and a save whose columns no longer match the SQL runs
 * that preview itself first. Validation messages sit under their fields, with
 * a linked summary at the foot, the same way the metric form reports them.
 */
export function FactTableForm({
  slug,
  factTable,
  dataSources,
  onClose: leave,
  notice,
}: FactTableFormProps) {
  const qc = useQueryClient()
  // Fact-table writes and previews are editor-only.
  const canWrite = useCanWriteProject()
  const isNew = !factTable
  const { confirm, dialog: confirmDialog } = useConfirm()
  // A save whose columns are out of date reads them first, for seconds. The
  // form is locked meanwhile, so what is saved is what was read, and leaving
  // withdraws the save rather than letting it land after a Discard.
  const saveRequests = useRequestScope('')
  const [readingForSave, setReadingForSave] = useState(false)
  const locked = !canWrite || readingForSave
  const onClose = () => {
    saveRequests.cancel()
    setReadingForSave(false)
    leave()
  }
  // The top bar names the edited table after "Fact tables", as the heading
  // does.
  usePageTitle(factTable ? editPageTitle(factTable.display_name) : null)

  const [displayName, setDisplayName] = useState(factTable?.display_name ?? '')
  const [name, setName] = useState(factTable?.name ?? '')
  // Same pre-fill as the metric form: the internal name follows the
  // display name until the user types into it directly.
  const [nameEdited, setNameEdited] = useState(false)
  // Stands in for a display name with no Latin letters to derive from; minted
  // once so it does not churn while the user types.
  const [fallbackName] = useState(() => `fact_${Date.now().toString(36)}`)
  const onDisplayNameChange = (value: string) => {
    setDisplayName(value)
    // Creation only — the internal name is immutable afterwards.
    if (isNew && !nameEdited) setName(toIdentifier(value, fallbackName))
  }
  const onNameChange = (value: string) => {
    setNameEdited(true)
    setName(value)
  }
  const [description, setDescription] = useState(factTable?.description ?? '')
  // A new table takes the first palette colour no listed table uses, as a new
  // metric does.
  const [color, setColor] = useState(
    () =>
      factTable?.color
      ?? nextMetricColor(
        (qc.getQueryData<FactTableListResponse>(factTablesKey(slug))?.items ?? []).map(t => t.color),
      ),
  )
  const [dataSourceId, setDataSourceId] = useState(factTable?.data_source_id ?? '')
  const [sql, setSql] = useState(factTable?.sql ?? '')
  const [timestampColumn, setTimestampColumn] = useState(factTable?.timestamp_column ?? '')
  // The column a preview filled the empty timestamp in with, said beside it
  // until the author changes it.
  const [detectedTimestamp, setDetectedTimestamp] = useState<string | null>(null)
  const onTimestampChange = (value: string) => {
    setDetectedTimestamp(null)
    setTimestampColumn(value)
  }

  // Persisted introspection: populated by a successful preview, seeded from the
  // existing fact table when editing.
  const [columns, setColumns] = useState<FactTableColumn[]>(factTable?.columns ?? [])
  // A row filter runs over this table's own output, so its editor completes
  // against the introspected columns, not every table in the warehouse.
  const rowFilterTables = useMemo(
    () => [
      {
        name: name || 'fact_table',
        columns: columns.map(column => ({ name: column.name, data_type: column.type })),
      },
    ],
    [name, columns],
  )
  // The source + SQL the columns above describe. A saved table's stored columns
  // describe its stored SQL; a table saved with none describes nothing yet.
  const [introspectedFor, setIntrospectedFor] = useState<string | null>(() =>
    factTable && factTable.columns.length > 0
      ? introspectionKey(factTable.data_source_id ?? '', factTable.sql)
      : null,
  )
  const columnsAreCurrent = introspectedFor === introspectionKey(dataSourceId, sql)
  const [identifierColumns, setIdentifierColumns] = useState<string[]>(
    factTable?.identifier_columns ?? [],
  )
  // The backend's *suggested* identifiers for this session. There are no
  // suggestions until a preview runs, so this starts empty even when editing:
  // the saved `identifier_columns` are the user's picks, NOT prior suggestions.
  // Seeding this from `identifier_columns` made the first preview of
  // an edit session treat saved manual picks as stale suggestions and silently
  // uncheck the ones the tightened count_distinct heuristic no longer returns.
  const [identifierCandidates, setIdentifierCandidates] = useState<string[]>([])
  const [rowFilters, setRowFilters] = useState<RowFilterDraft[]>(() =>
    (factTable?.row_filters ?? []).map(filter => ({ ...filter, id: uid() })),
  )

  // Messages appear once a save was tried, then follow the edits live.
  const [submitAttempted, setSubmitAttempted] = useState(false)

  const dataSourceOptions = useMemo(
    () => toOptions('Select data source…', dataSources.map(ds => ({ value: ds.id, label: ds.name }))),
    [dataSources],
  )
  // Nothing this project may use: said where the select would be, rather than
  // a select with only its placeholder.
  const noDataSources = dataSources.length === 0

  // Drive the SQL editor's dialect highlighting + schema-aware autocomplete from
  // the selected data source (same wiring as the scans base-query editor).
  const selectedDataSource = useMemo(
    () => dataSources.find(ds => ds.id === dataSourceId),
    [dataSources, dataSourceId],
  )
  // The schema route is editor-only, so a read-only visitor would get a 403
  // for autocomplete they cannot use: skip the request instead.
  const { data: sqlSchemaData } = useDataSourceSchema(canWrite ? dataSourceId || undefined : undefined)

  // Timestamp-typed columns first: they are the only sensible picks.
  const timestampSuggestions = useMemo(
    () =>
      [...columns]
        .sort((a, b) => Number(typeTone(b.type) === 'info') - Number(typeTone(a.type) === 'info'))
        .map(column => column.name),
    [columns],
  )

  const applyPreview = (res: FactTablePreviewResponse, request: PreviewRequest): Introspection => {
    // Returned for a save in this same tick; the functional update keeps a
    // pick the user toggled while the preview was in flight.
    const nextIdentifiers = mergeIdentifierPicks(identifierColumns, identifierCandidates, res)
    setColumns(res.columns)
    setIdentifierColumns(current => mergeIdentifierPicks(current, identifierCandidates, res))
    setIdentifierCandidates(res.identifier_candidates)
    setIntrospectedFor(introspectionKey(request.dataSourceId, request.sql))
    // An empty timestamp takes the one timestamp-typed column, when there is
    // exactly one: the author no longer types a name the preview already knows.
    if (!request.timestampColumn.trim()) {
      const timeColumns = res.columns.filter(column => typeTone(column.type) === 'info')
      if (timeColumns.length === 1) {
        setTimestampColumn(timeColumns[0]!.name)
        setDetectedTimestamp(timeColumns[0]!.name)
      }
    }
    return { columns: res.columns, identifierColumns: nextIdentifiers }
  }

  const previewMut = useMutation({
    // Rendered inline under the button ("Could not preview columns").
    meta: SILENT_ERROR_META,
    mutationFn: (request: PreviewRequest): Promise<FactTablePreviewResponse> =>
      factTablesApi.preview(slug, {
        data_source_id: request.dataSourceId || null,
        sql: request.sql,
        timestamp_column: request.timestampColumn.trim() || null,
      }),
  })

  const currentPreviewRequest = (): PreviewRequest => ({ dataSourceId, sql, timestampColumn })

  // The source + SQL last sent for introspection, whatever came back: a failed
  // read is not retried on a timer, only after the next edit or click.
  const [attemptedFor, setAttemptedFor] = useState<string | null>(null)
  // Set by the first Preview click: from then on an edit to the SQL or the
  // source re-reads the columns by itself once typing pauses. Never
  // before it — each read runs the query against the warehouse.
  const [autoPreview, setAutoPreview] = useState(false)

  const startPreview = () => {
    const request = currentPreviewRequest()
    setAttemptedFor(introspectionKey(request.dataSourceId, request.sql))
    previewMut.mutate(request, { onSuccess: res => applyPreview(res, request) })
  }
  const runPreview = () => {
    setAutoPreview(true)
    startPreview()
  }
  const currentInputKey = introspectionKey(dataSourceId, sql)
  const autoPreviewPending =
    canWrite
    && autoPreview
    && !columnsAreCurrent
    && !!sql.trim()
    && !!dataSourceId
    && attemptedFor !== currentInputKey
  useDebouncedRerun({
    armed: autoPreview && canWrite,
    stale: autoPreviewPending && !previewMut.isPending,
    inputKey: currentInputKey,
    run: startPreview,
  })

  const validate = () =>
    validateFactTable({
      isNew,
      displayName,
      name,
      dataSourceId,
      sql,
      timestampColumn,
      columns,
      columnsAreCurrent,
      rowFilters,
    })

  const fieldErrors: FieldErrors = submitAttempted ? validate() : {}
  const errorEntries = Object.entries(fieldErrors)

  function buildCreatePayload(introspection: Introspection): FactTableCreate {
    return {
      color,
      columns: introspection.columns,
      data_source_id: dataSourceId || null,
      description,
      display_name: displayName.trim(),
      identifier_columns: introspection.identifierColumns,
      name: name.trim(),
      row_filters: cleanRowFilters(rowFilters),
      sql,
      timestamp_column: timestampColumn.trim(),
    }
  }

  function buildUpdatePayload(introspection: Introspection): FactTableUpdate {
    // `name` is immutable, so it is intentionally excluded from the update.
    return {
      color,
      columns: introspection.columns,
      data_source_id: dataSourceId || null,
      description,
      display_name: displayName.trim(),
      identifier_columns: introspection.identifierColumns,
      row_filters: cleanRowFilters(rowFilters),
      sql,
      timestamp_column: timestampColumn.trim(),
    }
  }

  // The values the form opened with, in the shape a save sends: an update
  // carries only what differs from them.
  const [openedWith] = useState(() => buildUpdatePayload({ columns, identifierColumns }))

  // Every input a save would send, as one comparable string; the first render's
  // value is the baseline. Row filters drop their client-side ids,
  // which are fresh on every mount.
  const draftSnapshot = JSON.stringify({
    displayName, name, description, color, dataSourceId, sql, timestampColumn,
    columns, identifierColumns,
    rowFilters: rowFilters.map(filter => [filter.name, filter.sql]),
  })
  const [initialSnapshot] = useState(draftSnapshot)
  // A viewer's form is disabled and so never dirty.
  // Being asked whether to leave withdraws the waiting save too: it would
  // otherwise land behind the question, where "Discard changes" cannot undo it.
  const unsaved = useUnsavedChangesGuard(canWrite && draftSnapshot !== initialSnapshot, {
    onAsk: () => {
      saveRequests.cancel()
      setReadingForSave(false)
    },
  })

  const saveMut = useMutation({
    // Rendered inline at the foot of the form ("Could not save …").
    meta: SILENT_ERROR_META,
    mutationFn: async (request: SaveRequest) => {
      if ('create' in request) return factTablesApi.create(slug, request.create)
      // Nothing was changed: nothing to send, and the save still closes the form.
      if (Object.keys(request.update).length === 0) return factTable!
      return factTablesApi.update(slug, factTable!.id, request.update)
    },
    onSuccess: () => {
      unsaved.release()
      void qc.invalidateQueries({ queryKey: factTablesKey(slug) })
      if (factTable) void qc.invalidateQueries({ queryKey: projectFactTableKey(slug) })
      void qc.invalidateQueries({ queryKey: metricGeneratedSqlKey(slug) })
      onClose()
    },
  })

  // The list row's confirmation: the delete runs in the dialog, and a 409
  // naming the metrics that still read this table shows there. `ok` means the
  // table is gone.
  const onDelete = async () => {
    if (!factTable) return
    const ok = await confirm(deleteFactTableConfirmation(factTable, slug, qc))
    if (!ok) return
    unsaved.release()
    onClose()
  }

  // Focus asked for after an awaited preview has to wait for the render that
  // carries its result. Focusing at once hit a Preview button still disabled by
  // the pending mutation (TanStack notifies on a later tick), or a timestamp
  // input whose error and aria-describedby did not exist yet, so focus stayed
  // on Save. The id waits here until a commit shows a focusable target.
  const pendingFocusRef = useRef<string | null>(null)
  useEffect(() => {
    const fieldId = pendingFocusRef.current
    if (!fieldId) return
    const el = document.getElementById(fieldId)
    if (!el || (el instanceof HTMLButtonElement && el.disabled)) return
    pendingFocusRef.current = null
    focusField(fieldId)
  })

  const onSubmit = async () => {
    pendingFocusRef.current = null
    setSubmitAttempted(true)
    const firstKey = Object.keys(validate())[0]
    if (firstKey) {
      focusField(firstKey)
      return
    }
    // Columns are what every fact metric on this table picks its measure,
    // breakdown and condition columns from. Saving without a preview stored
    // none, and editing the SQL after one stored the old list, so a
    // save whose columns do not describe this source + SQL introspects first.
    let introspection: Introspection = { columns, identifierColumns }
    if (!columnsAreCurrent) {
      const request = currentPreviewRequest()
      setAttemptedFor(introspectionKey(request.dataSourceId, request.sql))
      const ticket = saveRequests.begin()
      setReadingForSave(true)
      let res: FactTablePreviewResponse
      try {
        res = await previewMut.mutateAsync(request)
      } catch {
        if (!ticket.isCurrent()) return
        setReadingForSave(false)
        // The preview's own inline error says why; the save waits for it.
        pendingFocusRef.current = PREVIEW_ERROR_ID
        return
      }
      if (!ticket.isCurrent()) return
      setReadingForSave(false)
      introspection = applyPreview(res, request)
      if (timestampColumnError(timestampColumn, res.columns)) {
        pendingFocusRef.current = 'fact-timestamp'
        return
      }
    }
    saveMut.mutate(
      factTable
        ? { update: changedFields(buildUpdatePayload(introspection), openedWith, [QUERY_FIELDS]) }
        : { create: buildCreatePayload(introspection) },
    )
  }

  // The backend's suggestions the picks do not match yet, offered as one click
  // instead of a line repeating what the ticked boxes already show.
  const unusedSuggestions = identifierCandidates.filter(
    candidate =>
      !identifierColumns.includes(candidate) && columns.some(column => column.name === candidate),
  )
  const applySuggestions = () => {
    setIdentifierColumns(current => [...current, ...unusedSuggestions.filter(c => !current.includes(c))])
  }

  const toggleIdentifier = (columnName: string) => {
    setIdentifierColumns(current =>
      current.includes(columnName)
        ? current.filter(c => c !== columnName)
        : [...current, columnName],
    )
  }

  const addRowFilter = () => {
    setRowFilters(current => [...current, { id: uid(), name: '', sql: '' }])
  }

  const updateRowFilter = (id: string, patch: Partial<FactTableRowFilter>) => {
    setRowFilters(current =>
      current.map(filter => (filter.id === id ? { ...filter, ...patch } : filter)),
    )
  }

  const removeRowFilter = (id: string) => {
    setRowFilters(current => current.filter(filter => filter.id !== id))
  }

  const busy = saveMut.isPending || previewMut.isPending

  return (
    <div className="h-full">
      {unsaved.dialog}
      {confirmDialog}
      {/* The metric editor's width and heading, so the two sibling editors
          read as one family; the shell pads the page. */}
      <PageContainer width="narrow">
        {/* `noValidate`: rules are checked in `validate` and named inline, never
            by a browser bubble. */}
        <form
          noValidate
          onSubmit={e => {
            e.preventDefault()
            void onSubmit()
          }}
        >
          <PageHeader
            className="mb-[18px]"
            back={<PageBackLink label="Fact tables" onClick={onClose} />}
            // The back link already names the parent on a new table.
            eyebrow={factTable ? 'Quality · Fact table' : undefined}
            // The edited table is named, so two open editors are told apart.
            title={
              factTable
                ? `${canWrite ? 'Edit' : 'Fact table'} · ${factTable.display_name}`
                : 'New fact table'
            }
          />
          {!canWrite && <ReadOnlyNotice className="mb-[18px]" />}
          {notice}

          {/* A viewer gets the definition read-only: `disabled` on a fieldset
              reaches every native control inside it. `contents` keeps it out of
              the layout. */}
          <fieldset disabled={locked} className="contents">
            <FactTableDetailsSection
              isNew={isNew}
              displayName={displayName}
              name={name}
              description={description}
              color={color}
              fieldErrors={fieldErrors}
              onDisplayNameChange={onDisplayNameChange}
              onNameChange={onNameChange}
              onDescriptionChange={setDescription}
              onColorChange={setColor}
            />

            <FactTableQuerySection
              noDataSources={noDataSources}
              dataSourceId={dataSourceId}
              dataSourceOptions={dataSourceOptions}
              sql={sql}
              dialect={selectedDataSource?.db_type}
              tables={sqlSchemaData?.tables}
              locked={locked}
              fieldErrors={fieldErrors}
              onDataSourceChange={setDataSourceId}
              onSqlChange={setSql}
            />

            <FactTableColumnsSection
              canWrite={canWrite}
              columns={columns}
              columnsAreCurrent={columnsAreCurrent}
              identifierColumns={identifierColumns}
              unusedSuggestions={unusedSuggestions}
              timestampColumn={timestampColumn}
              timestampSuggestions={timestampSuggestions}
              detectedTimestamp={detectedTimestamp}
              autoPreviewPending={autoPreviewPending}
              previewDisabled={previewMut.isPending || !sql.trim() || !dataSourceId}
              previewPending={previewMut.isPending}
              isPreviewError={previewMut.isError}
              previewError={previewMut.error}
              fieldErrors={fieldErrors}
              onRunPreview={runPreview}
              onToggleIdentifier={toggleIdentifier}
              onApplySuggestions={applySuggestions}
              onTimestampChange={onTimestampChange}
            />

            <FactTableRowFiltersSection
              rowFilters={rowFilters}
              dialect={selectedDataSource?.db_type}
              tables={rowFilterTables}
              locked={locked}
              fieldErrors={fieldErrors}
              onAdd={addRowFilter}
              onUpdate={updateRowFilter}
              onRemove={removeRowFilter}
            />
          </fieldset>

          <FactTableFormFooter
            slug={slug}
            factTableId={factTable?.id ?? null}
            canWrite={canWrite}
            isNew={isNew}
            errorEntries={errorEntries}
            isSaveError={saveMut.isError}
            saveError={saveMut.error}
            busy={busy}
            saving={saveMut.isPending || previewMut.isPending}
            onDelete={() => {
              void onDelete()
            }}
            onClose={onClose}
          />
        </form>
      </PageContainer>
    </div>
  )
}
