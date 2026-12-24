import { useMemo, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { metricsCatalogApi } from '@/api/metricsCatalog'
import { useOwnerCandidates } from '@/hooks/useOwnerCandidates'
import { ReadOnlyNotice } from '@/components/states'
import { PageBackLink, PageHeader } from '@/components/primitives/page-header'
import { PageContainer } from '@/components/primitives/page-container'
import { useConfirm } from '@/hooks/useConfirm'
import { useDataSourceSchema } from '@/hooks/useDataSourceSchema'
import { eventRosterQuery } from '@/hooks/useEventRoster'
import { useServerDraft } from '@/hooks/useServerDraft'
import { useUnsavedChangesGuard } from '@/hooks/useUnsavedChangesGuard'
import { editPageTitle, usePageTitle } from '@/components/shell-chrome-context'
import { sameValue } from '@/lib/draftRebase'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { focusField } from '@/lib/fieldErrors'
import { isIntervalFinerThan } from '@/lib/metricFormat'
import { useCanWriteProject } from '@/lib/permissions'
import {
  activeSignalsKey,
  metricDefinitionKey,
  metricDrilldownKeys,
  metricGeneratedSqlKey,
  metricsCatalogKey,
} from '@/lib/queryKeys'
import type {
  DataSource,
  MetricDefinitionDetailResponse,
  MetricKind,
  MetricScanInterval,
  MetricStatus,
} from '@/types'
import { MonitoringFields } from '../MonitoringFields'
import {
  NEW_METRIC_KIND,
  columnsOfReferencedTables,
  draftFromMetric,
  nextMetricColor,
  toIdentifier,
  validateDraft,
  type FactComposition,
  type MetricDraft,
} from '../metricDraft'
import {
  REBASE_OPTIONS,
  REBASE_OPTIONS_OTHER_KIND,
  switchKind,
  type SetAsideKind,
} from '../kindSwitch'
import { definitionDiffersFromStored } from '../definitionChange'
import {
  buildCreatePayload,
  buildDefinitionPayload,
  buildUpdatePatch,
  type OperandColumns,
} from '../metricPayload'
import {
  isPristineStarterSql,
  starterSql,
  type MetricTemplate,
  type SqlTemplateId,
} from '../metricTemplates'
import { sqlPreviewKey, sqlPreviewRequest, type SqlPreviewRun } from '../sqlPreview'
import { useFactTableDetails } from '../useFactTableDetails'
import {
  DEFINITION_CHANGE_MESSAGE,
  cachedCatalogItems,
  type SaveRequest,
} from './metricFormHelpers'
import { MetricDefinitionSection, MetricTemplateBanner } from './MetricDefinitionSection'
import { MetricKindSection } from './MetricKindSection'
import { MetricDetailsSection } from './MetricDetailsSection'
import { MetricFormFooter } from './MetricFormFooter'

interface MetricFormProps {
  slug: string
  metric: MetricDefinitionDetailResponse | null
  dataSources: DataSource[]
  /** The data-source list failed; only a SQL metric needs it, so it is shown there. */
  dataSourcesError?: unknown
  onRetryDataSources?: () => void
  /** Cancel / back. */
  onClose: () => void
  /**
   * The header's "Metrics" link; defaults to {@link onClose}. The route sends
   * it to the catalog it names, while Cancel returns to wherever the editor
   * was opened from.
   */
  onBack?: () => void
  /** Shown under the header, e.g. that the metric could not be refreshed. */
  notice?: ReactNode
  /** After a successful save; defaults to {@link onClose}. */
  onSaved?: (metricId: string, created: boolean) => void
}

/**
 * Create / edit a catalog metric. The internal name remains immutable after
 * creation, while kind + collection config can be redefined through the
 * update `definition` block. Client-side validation mirrors the backend
 * discriminated-union rules; server 422s surface through ErrorState.
 *
 * All form state is one {@link MetricDraft}; the payload, validation and
 * change detection are pure functions of it (metricDraft.ts, metricPayload.ts),
 * and each kind renders its own section component.
 */
export function MetricForm({
  slug,
  metric,
  dataSources,
  dataSourcesError,
  onRetryDataSources,
  onClose,
  onBack,
  notice,
  onSaved,
}: MetricFormProps) {
  const qc = useQueryClient()
  // Create, update and preview are all EditorUserDep.
  const canWrite = useCanWriteProject()
  const isNew = !metric

  // Dimension columns each kind had in this session, set aside on a kind switch.
  const [setAsideKinds, setSetAsideKinds] = useState<Partial<Record<MetricKind, SetAsideKind>>>({})
  // Whether the draft is, right now, of another kind than the stored metric.
  const [isOtherKind, setIsOtherKind] = useState(false)

  // A new metric takes the first colour no cached catalog metric uses.
  // An edited one is followed: a refetch may bring a status set in the catalog
  // or a colleague's edit, after the form opened on a cached copy.
  const { draft, base, setDraft, patch, reset } = useServerDraft(
    metric,
    stored =>
      draftFromMetric(
        stored,
        stored ? undefined : nextMetricColor(cachedCatalogItems(qc, slug).map(item => item.color)),
      ),
    isOtherKind ? REBASE_OPTIONS_OTHER_KIND : REBASE_OPTIONS,
  )
  // The hook takes its options before it returns the draft they depend on, so
  // the answer is kept from the render before.
  if (isOtherKind !== (draft.kind !== base.kind)) setIsOtherKind(draft.kind !== base.kind)

  // Tracks whether the user has typed the internal name directly; once they
  // have, we stop auto-deriving it from the display name.
  const [nameEdited, setNameEdited] = useState(false)
  // Stands in for a display name with no Latin letters to derive from; minted
  // once so it does not churn while the user types.
  const [fallbackName] = useState(() => `metric_${Date.now().toString(36)}`)
  // Which starter scaffold seeded the SQL, if any. Non-null only while the SQL is
  // still template output; it is what lets a data-source switch re-render the
  // query for the newly-selected warehouse.
  const [sqlTemplateId, setSqlTemplateId] = useState<SqlTemplateId | null>(null)
  // How the last SQL preview ended, which says something only while the draft
  // still holds the inputs it ran against.
  const [lastPreview, setLastPreview] = useState<SqlPreviewRun | null>(null)
  const previewRun =
    lastPreview?.inputKey === sqlPreviewKey(sqlPreviewRequest(draft)) ? lastPreview : null
  // The columns a clean preview of this query returned — what it projects.
  const previewColumns = previewRun?.columns ?? null
  // Creating from here asks first.
  const sqlPreviewFailed = previewRun?.failed ?? false
  const onPreviewSettled = (run: SqlPreviewRun) =>
    setLastPreview(previous =>
      // A re-run of the same query that failed does not unlearn its columns.
      run.columns === null && previous?.inputKey === run.inputKey
        ? { ...run, columns: previous.columns }
        : run,
    )
  // Errors are shown only once a submit was attempted, then re-derived from the
  // draft on every render: fixing a field clears its message, and a field that
  // stops rendering takes its message with it.
  const [submitAttempted, setSubmitAttempted] = useState(false)
  const { confirm, dialog: confirmDialog } = useConfirm()

  // Create-only starter gallery: shown pristine above the form; picking a
  // template or "Start from scratch" dismisses it. Never shown when editing.
  const [showTemplates, setShowTemplates] = useState(isNew)
  // The template that seeded the form, named in a slim banner that reopens the
  // gallery, so the choice is neither invisible nor final.
  const [pickedTemplate, setPickedTemplate] = useState<MetricTemplate | null>(null)
  // Set when the Unit was filled in for the author because the metric became
  // a ratio, so the row can say why it changed.
  const [unitAutoSet, setUnitAutoSet] = useState(false)

  const facts = useFactTableDetails(slug, draft, dataSources, { loadList: isNew })
  // The unfiltered first page of the event picker, shared with it by key: a
  // new metric's kind step says when the project has no events. Silent: the
  // picker reports a roster that will not load, with a retry.
  const eventRoster = useQuery({ ...eventRosterQuery(slug, null, ''), enabled: isNew, meta: SILENT_ERROR_META })
  const noEvents = eventRoster.isSuccess && eventRoster.data.total === 0

  const [kindChosen, setKindChosen] = useState(!isNew)

  // Description and colour sit behind "More options"; the internal name is a
  // required field, so it stays in the Details card as on a fact table. An
  // edit whose metric has a description opens with it shown.
  const [moreOpen, setMoreOpen] = useState(!!metric?.description)
  // The top bar names the edited metric after "Metrics", as the heading
  // does.
  usePageTitle(metric ? editPageTitle(metric.display_name) : null)
  // Who can own the metric: the project's members. The picker falls back to
  // "No owner" plus the stored owner.
  const owners = useOwnerCandidates(slug, { meta: SILENT_ERROR_META })
  const ownerOptions = owners.options(metric?.owner_id)
  const operandColumns: OperandColumns = {
    numerator: facts.numerator.detail.columns,
    denominator: facts.denominator.detail.columns,
  }

  const selectedDataSource = dataSources.find(ds => ds.id === draft.dataSourceId)
  // The schema route is editor-only, so a read-only visitor would get a 403
  // for autocomplete they cannot use: skip the request instead.
  const { data: sqlSchemaData } = useDataSourceSchema(
    canWrite && draft.kind === 'sql' ? draft.dataSourceId || undefined : undefined,
  )

  // Columns this metric's own source can offer to the breakdown picker and the
  // column inputs: the fact table's for a fact metric; for SQL, what the last
  // preview returned, else the columns of the tables the query names.
  const sqlColumns = useMemo(() => {
    if (previewColumns) return previewColumns
    return columnsOfReferencedTables(sqlSchemaData?.tables ?? [], draft.metricSql)
  }, [previewColumns, sqlSchemaData, draft.metricSql])
  // The metric's own time column is never a breakdown.
  const timeColumn =
    draft.kind === 'fact'
      ? facts.numerator.detail.timestampColumn ?? ''
      : draft.kind === 'sql'
        ? draft.sqlTimeColumn.trim()
        : ''
  const columnChoices = (
    draft.kind === 'fact' ? facts.numerator.detail.columns.map(column => column.name) : sqlColumns
  ).filter(column => column !== timeColumn)

  const fieldErrors = useMemo(
    () => (submitAttempted ? validateDraft(draft, isNew) : {}),
    [submitAttempted, draft, isNew],
  )
  // Every "go to this field" — the submit, the error list, the Save bar —
  // goes through here. Nothing required sits in the fold, so it only focuses.
  const goToField = (key: string) => focusField(key)

  const definitionPayload = buildDefinitionPayload(draft, operandColumns)
  // What saving an edit would send: only what the author changed.
  const updatePatch = metric ? buildUpdatePatch(draft, base, operandColumns) : null
  // The definition this save sends, if any, against the one stored: the backend
  // deletes the metric's history when they differ. Compared with the
  // real payload rather than a draft hydrated from the same metric, so a stored
  // shape the form cannot reproduce warns instead of wiping silently.
  const definitionChanged =
    metric !== null
    && !!updatePatch?.definition
    && definitionDiffersFromStored(metric, updatePatch.definition)
  // What the series preview dry-runs: the same definition a save sends.
  const seriesRequest = definitionPayload.kind === 'sql' ? null : definitionPayload

  // An input the author changed and has not saved.
  const isDirty = !sameValue(draft, base)

  // The events kind is the default only where it can be completed: a
  // project with no events starts on a fact table if it has one, else on SQL.
  // Only an untouched form moves, and it stays untouched: the switch is the
  // form's starting point, not an edit the leave guard should ask about. Once
  // the author picks a kind or a template, their choice stands.
  const factTablesKnown = facts.noFactTables || facts.factTableOptions.length > 1
  if (
    isNew
    && !kindChosen
    && noEvents
    && factTablesKnown
    && draft.kind === NEW_METRIC_KIND
    && !isDirty
  ) {
    setKindChosen(true)
    reset({ ...draft, kind: facts.noFactTables ? 'sql' : 'fact' })
  }
  // A viewer's form is disabled and so never dirty.
  const unsaved = useUnsavedChangesGuard(canWrite && isDirty)

  const saveMut = useMutation({
    // Rendered inline at the foot of the form ("Could not save …").
    meta: SILENT_ERROR_META,
    mutationFn: async (request: SaveRequest) => {
      if ('create' in request) return metricsCatalogApi.create(slug, request.create)
      // Nothing was changed: nothing to send, and the save still closes the form.
      if (Object.keys(request.update).length === 0) return metric!
      return metricsCatalogApi.update(slug, metric!.id, request.update)
    },
    onSuccess: (saved, request) => {
      unsaved.release()
      void qc.invalidateQueries({ queryKey: metricsCatalogKey(slug) })
      void qc.invalidateQueries({ queryKey: metricGeneratedSqlKey(slug) })
      if (metric) {
        void qc.invalidateQueries({ queryKey: metricDefinitionKey(slug) })
        // A redefinition deleted the series, breakdowns and anomalies server-
        // side; the drilldown must not keep painting the old ones.
        for (const key of metricDrilldownKeys(slug, metric.id)) {
          void qc.invalidateQueries({ queryKey: key })
        }
        void qc.invalidateQueries({ queryKey: activeSignalsKey(slug) })
      }
      toast.success(
        !isNew
          ? 'Metric saved.'
          : 'create' in request && request.create.status === 'active'
            ? 'Metric created. Collection starts on the next scheduled run.'
            : 'Metric saved as a draft. It is not collected until you set it to Active.',
      )
      if (onSaved) onSaved(saved.id, isNew)
      else onClose()
    },
  })

  /**
   * Selecting a warehouse re-renders starter SQL for it.
   *
   * The starter query is dialect-specific — `toStartOfInterval` on ClickHouse,
   * `date_bin` on PostgreSQL, `TIMESTAMP_TRUNC` on BigQuery, `date_trunc` on
   * Databricks and Snowflake — so SQL seeded before a
   * source was picked (or picked for a *different* source) simply cannot run on this
   * one. It regenerates ONLY while the SQL is still pristine template output, so a
   * hand-written query is NEVER silently clobbered.
   */
  const onDataSourceChange = (value: string) => {
    const nextDbType = dataSources.find(ds => ds.id === value)?.db_type
    setDraft(current => ({
      ...current,
      dataSourceId: value,
      metricSql:
        sqlTemplateId !== null && isPristineStarterSql(sqlTemplateId, current.metricSql)
          ? starterSql(sqlTemplateId, nextDbType)
          : current.metricSql,
    }))
  }

  // The stored replay chunk belongs to the saved kind's collection; another
  // kind has none.
  const storedReplayChunk = (kind: MetricKind): MetricScanInterval | null =>
    metric?.kind === kind ? metric.replay_chunk_interval ?? null : null
  // What the save re-sends for `kind` at `interval`: the stored chunk, unless
  // it is finer than the interval — a 422 on a field this form does not show.
  // Derived afresh on every change, so moving the interval past the
  // chunk and back restores it rather than losing it for good.
  const savedReplayChunk = (kind: MetricKind, interval: MetricScanInterval) => {
    const chunk = storedReplayChunk(kind)
    return chunk && isIntervalFinerThan(chunk, interval) ? null : chunk
  }
  // The stored chunk this save would clear, said beside the interval only
  // while the interval actually suppresses it.
  const storedChunk = storedReplayChunk(draft.kind)
  const clearedReplayChunk = storedChunk && draft.replayChunkInterval === null ? storedChunk : null

  const onIntervalChange = (next: MetricScanInterval) => {
    patch({ interval: next, replayChunkInterval: savedReplayChunk(draft.kind, next) })
  }

  // Switching kind swaps which config fields render. Dimension columns belong
  // to one kind's source (a data-source schema, or a fact table), so they are
  // set aside rather than carried across.
  const applyKind = (next: MetricKind) => {
    setSubmitAttempted(false)
    setSetAsideKinds(current => ({
      ...current,
      [draft.kind]: {
        dimensions: {
          breakdownColumns: draft.breakdownColumns,
          appVersionColumn: draft.appVersionColumn,
          platformColumn: draft.platformColumn,
        },
        base,
      },
    }))
    setDraft(current => {
      const switched = switchKind(current, next, setAsideKinds[next], metric, base)
      return { ...switched, replayChunkInterval: savedReplayChunk(next, switched.interval) }
    })
  }
  // The history-loss confirm moved to submit, where it covers every change of
  // meaning, not only this one.
  const changeKind = (next: MetricKind) => {
    setKindChosen(true)
    if (next !== draft.kind) applyKind(next)
  }

  // A ratio reads as a fraction (0.08) until it has a unit: becoming one with
  // the Unit empty fills in `%` and says so.
  const ratioUnit = (becomesRatio: boolean): Partial<MetricDraft> => {
    if (!becomesRatio || draft.unit.trim()) return {}
    setUnitAutoSet(true)
    return { unit: '%' }
  }
  const onFactCompositionChange = (next: FactComposition) => {
    setSubmitAttempted(false)
    patch({ factComposition: next, ...ratioUnit(next === 'ratio') })
  }
  const onEventCompositionPatch = (next: Partial<MetricDraft>) => {
    if (next.composition !== undefined && next.composition !== draft.composition) {
      setSubmitAttempted(false)
      patch({ ...next, ...ratioUnit(next.composition === 'ratio') })
      return
    }
    patch(next)
  }

  const onDisplayNameChange = (value: string) => {
    // Pre-fill the internal name from the display name until the user edits it
    // directly (creation only — the internal name is immutable afterwards).
    patch(
      isNew && !nameEdited
        ? { displayName: value, name: toIdentifier(value, fallbackName) }
        : { displayName: value },
    )
  }

  const onSubmit = async (createStatus?: MetricStatus) => {
    if (facts.loading || facts.error) return
    setSubmitAttempted(true)
    const errs = validateDraft(draft, isNew)
    const firstKey = Object.keys(errs)[0]
    if (firstKey) {
      goToField(firstKey)
      return
    }
    // A create says its status through the button pressed: "Create and start
    // collecting" (active) or "Save as draft".
    const request: SaveRequest = updatePatch
      ? { update: updatePatch }
      : {
          create: {
            ...buildCreatePayload({ ...draft, status: createStatus ?? 'active' }, operandColumns),
            owner_id: draft.ownerId || null,
          },
        }
    if (definitionChanged) {
      const ok = await confirm({
        title: 'Delete this metric’s history?',
        message: DEFINITION_CHANGE_MESSAGE,
        variant: 'danger',
        confirmLabel: 'Save and delete history',
      })
      if (!ok) return
    }
    // `previewColumns` is there only after a clean preview of the current
    // inputs, whoever changed them (typing, a source, a template). So a query
    // never previewed is asked about too, not only one whose preview failed.
    if (isNew && draft.kind === 'sql' && (sqlPreviewFailed || previewColumns === null)) {
      const ok = await confirm({
        title: sqlPreviewFailed
          ? 'Create a metric whose preview failed?'
          : 'Create a metric that hasn’t previewed?',
        message: sqlPreviewFailed
          ? "The query hasn't previewed successfully, so collection will likely fail the same way. Create it anyway?"
          : 'Run Preview first to check the query returns what this metric expects. Collection fails on the first run if it does not. Create it anyway?',
        confirmLabel: 'Create anyway',
      })
      if (!ok) return
    }
    saveMut.mutate(request)
  }

  // Seed the create form from a starter template, then reveal the (now
  // prefilled) form. Only editable presentation + kind-shape fields are set;
  // project-specific refs (data source, fact table, events, columns) stay empty
  // so the user still points the metric at their own data.
  const applyTemplate = (template: MetricTemplate) => {
    const { seed } = template
    setKindChosen(true)
    applyKind(seed.kind)
    // A template's generic name ("Conversion") may already be taken: suffix it
    // the way Duplicate does, so the seeded internal name does not 409.
    const takenNames = new Set(cachedCatalogItems(qc, slug).map(item => item.display_name.toLowerCase()))
    let seededName = seed.displayName
    for (let n = 2; takenNames.has(seededName.toLowerCase()); n += 1) {
      seededName = `${seed.displayName} ${n}`
    }
    onDisplayNameChange(seededName)
    setDraft(current => ({
      ...current,
      unit: seed.unit,
      anomalyDetection: seed.anomalyDetection,
      interval: seed.interval ?? current.interval,
      composition: seed.composition ?? current.composition,
      factComposition: seed.factComposition ?? current.factComposition,
      numeratorOp: seed.aggregation
        ? { ...current.numeratorOp, aggregation: seed.aggregation }
        : current.numeratorOp,
      // Render for whatever source is selected right now (usually none, on the
      // create screen); a data-source pick re-renders it.
      metricSql:
        seed.sqlTemplate !== undefined
          ? starterSql(seed.sqlTemplate, selectedDataSource?.db_type)
          : current.metricSql,
      sqlTimeColumn: seed.sqlTimeColumn ?? current.sqlTimeColumn,
    }))
    if (seed.sqlTemplate !== undefined) setSqlTemplateId(seed.sqlTemplate)
    setUnitAutoSet(false)
    setPickedTemplate(template)
    setShowTemplates(false)
  }

  const errorEntries = Object.entries(fieldErrors)

  return (
    <div className="h-full">
      {/* The shell pads the page; the form adds none of its own. */}
      <PageContainer width="narrow">
        {/* `noValidate`: every rule is checked by `validateDraft` and named inline
            and in the list above Save, never by a browser bubble. */}
        <form
          noValidate
          onSubmit={e => {
            e.preventDefault()
            void onSubmit()
          }}
        >
          <PageHeader
            className="mb-[18px]"
            back={<PageBackLink label="Metrics" onClick={onBack ?? onClose} />}
            // A new metric has no name to tell apart; the back link already says
            // where it lives, so the eyebrow would say "Metric" a third time.
            eyebrow={metric ? 'Quality · Metric' : undefined}
            // The edited metric is named, so two open editors are told apart.
            title={metric ? `${canWrite ? 'Edit' : 'Metric'} · ${metric.display_name}` : 'New metric'}
          />
          {!canWrite && <ReadOnlyNotice className="mb-[18px]" />}
          {notice}

          {/* A viewer gets the definition read-only: `disabled` on a fieldset
              reaches every native control inside it. `contents` keeps it out of
              the layout. */}
          <fieldset disabled={!canWrite} className="contents">
            <MetricTemplateBanner
              isNew={isNew}
              showTemplates={showTemplates}
              pickedTemplate={pickedTemplate}
              onPickTemplate={applyTemplate}
              onShowTemplates={setShowTemplates}
            />

            <MetricKindSection
              slug={slug}
              isNew={isNew}
              kind={draft.kind}
              noEvents={noEvents}
              noFactTables={facts.noFactTables}
              onChangeKind={changeKind}
            />

            <MetricDefinitionSection
              slug={slug}
              metric={metric}
              draft={draft}
              fieldErrors={fieldErrors}
              canWrite={canWrite}
              definitionChanged={definitionChanged}
              dataSources={dataSources}
              dataSourcesError={dataSourcesError}
              onRetryDataSources={onRetryDataSources}
              onDataSourceChange={onDataSourceChange}
              onIntervalChange={onIntervalChange}
              clearedReplayChunk={clearedReplayChunk}
              schemaTables={sqlSchemaData?.tables}
              sqlColumns={sqlColumns}
              onPreviewSettled={onPreviewSettled}
              facts={facts}
              onFactCompositionChange={onFactCompositionChange}
              onEventCompositionPatch={onEventCompositionPatch}
              onPatch={patch}
              seriesRequest={seriesRequest}
            />

            <MetricDetailsSection
              isNew={isNew}
              draft={draft}
              fieldErrors={fieldErrors}
              unitAutoSet={unitAutoSet}
              ownerOptions={ownerOptions}
              moreOpen={moreOpen}
              onToggleMore={() => setMoreOpen(open => !open)}
              onDisplayNameChange={onDisplayNameChange}
              onNameChange={value => {
                setNameEdited(true)
                patch({ name: value })
              }}
              onUnitChange={value => {
                setUnitAutoSet(false)
                patch({ unit: value })
              }}
              onPatch={patch}
            />

            <MonitoringFields
              draft={draft}
              patch={patch}
              columnChoices={columnChoices}
              columnSource={draft.kind === 'fact' ? 'fact' : previewColumns ? 'preview' : 'schema'}
            />
          </fieldset>

          <MetricFormFooter
            canWrite={canWrite}
            isNew={isNew}
            errorEntries={errorEntries}
            saveError={saveMut.error}
            isSaveError={saveMut.isError}
            isSavePending={saveMut.isPending}
            saveBlocked={facts.loading || facts.error != null}
            onGoToField={goToField}
            onClose={onClose}
            onSaveDraft={() => void onSubmit('draft')}
          />
        </form>
      </PageContainer>
      {confirmDialog}
      {unsaved.dialog}
    </div>
  )
}
