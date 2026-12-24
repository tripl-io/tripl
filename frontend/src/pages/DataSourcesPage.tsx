import { cn } from '@/lib/utils'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { toast } from 'sonner'
import { onboardingStepHref, parseOnboardingReturn } from '@/components/onboarding-steps'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { dataSourcesApi } from '@/api/dataSources'
import { dataSourceDeleteMessage, dataSourceDeleteRequireText } from './dataSourceDelete'
import { useRequestScope } from '@/hooks/useRequestScope'
import { rebaseDraft, sameValue } from '@/lib/draftRebase'
import { useConfirm } from '@/hooks/useConfirm'
import { UNSAVED_CHANGES_MESSAGE, useDirtySinceOpen } from '@/hooks/useUnsavedChangesGuard'
import { LEAVE_CONFIRMED, useUnsavedChanges } from '@/components/settings/unsaved-changes'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import type { DataSource, DbType } from '@/types'
import { DB_TYPE_OPTIONS, dbTypeLabel } from '@/types'
import { Button } from '@/components/ui/button'
import { DialogFormFooter } from '@/components/forms/DialogFormFooter'
import { IconButton } from '@/components/ui/icon-button'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NativeSelect } from '@/components/settings/kit'
import { ConnectionSettingsFields } from '@/components/data-sources/connection-settings-fields'
import { ConnectionCoreFields } from '@/components/data-sources/connection-core-fields'
import { UsedByScans } from '@/components/data-sources/used-by-scans'
import { DataSourceFreshnessChip } from '@/components/data-sources/data-source-freshness'
import { DB_TYPE_PICKER_OPTIONS } from '@/components/data-sources/db-type-picker'
import { DbTypePreviewChip, DbTypePreviewNote } from '@/components/data-sources/db-type-preview'
import {
  EMPTY_CONNECTION_CORE_FORM,
  buildCoreCreatePayload,
  connectionCoreMissing,
  buildCoreUpdatePayload,
  connectionCoreSecretError,
  coreConnectionChanged,
  dataSourceToCoreForm,
  serverCoreErrors,
  type ConnectionCoreForm,
  type CoreMissing,
} from '@/components/data-sources/connection-core'
import { FieldError } from '@/components/forms/FieldError'
import { examplePlaceholder } from '@/components/forms/placeholders'
import { REQUIRED_MESSAGE, focusFirstInvalid, invalidAria } from '@/components/forms/validation'
import {
  EMPTY_CONNECTION_SETTINGS_FORM,
  buildConnectionSettings,
  connectionSettingsToForm,
  editedSettingsErrors,
  type ConnectionSettingsForm,
  type SettingsErrors,
} from '@/components/data-sources/connection-settings'
import { EmptyState } from '@/components/empty-state'
import { ErrorState } from '@/components/error-state'
import { StatValueSkeleton } from '@/components/states'
import { Skeleton } from '@/components/ui/skeleton'
import { DemoSourceBadge } from '@/demo/capabilityBadges'
import { isDemoSource } from '@/components/onboarding-utils'
import { SrcIcon } from '@/pages/settings/scans/scanLayout'
import { Chip } from '@/components/primitives/chip'
import { MiniStat, MiniStatStrip } from '@/components/primitives/mini-stat'
import {
  CheckCircle2,
  Clock,
  Database,
  Lock,
  Pencil,
  Plug,
  Plus,
  Trash2,
  XCircle,
} from 'lucide-react'
import { dataSourceHealthLexeme, dataSourceLastSeenAt, isDataSourceStale } from '@/lib/statusLexicon'
import { getErrorMessage } from '@/lib/utils'
import { formatDate, formatRelativeTime } from '@/lib/datetime'
import { dataSourcesKey } from '@/lib/queryKeys'
import { useIsOwner } from '@/lib/permissions'
import { usePublicDemo } from '@/lib/deploymentMode'
import { currentOrgSlug, projectPath, settingsPath } from '@/lib/navigation'

const EMPTY_DATA_SOURCES: DataSource[] = []

// A source not seen working (successful test or scan) within the shared window
// is no longer a trustworthy "healthy" signal, so we surface staleness instead
// of a confident green status.
const isHealthCheckStale = isDataSourceStale

/**
 * Inline validation for the connection dialogs: a malformed service-account
 * key or PEM block, a missing user name, a Trino password over HTTP or a
 * qualified schema name is caught here instead of at connect time.
 *
 * Settings fields are checked once they differ from `baseline`
 * (`editedSettingsErrors`): on edit that is the stored settings, so a
 * certificate saved before a check existed cannot block an unrelated rename;
 * on create it is the empty form.
 */
interface ConnectionErrors {
  secret: string | null
  settings: SettingsErrors
  /** Required core fields left empty, flagged inline under each. */
  missing: CoreMissing
}

const NO_CONNECTION_ERRORS: ConnectionErrors = { secret: null, settings: {}, missing: {} }

interface ConnectionErrorContext {
  mode: 'create' | 'edit'
  baseline: ConnectionSettingsForm
  /** Whether the source being edited stores a password; false on create. */
  passwordSet: boolean
  /** The saved host and port the stored password is sent to; absent on create. */
  stored?: { host: string; port: number }
}

const CREATE_CONTEXT: ConnectionErrorContext = {
  mode: 'create',
  baseline: EMPTY_CONNECTION_SETTINGS_FORM,
  passwordSet: false,
}

// Some rules read both forms: the Databricks sign-in (a setting) decides
// whether the username is required, and the Trino scheme whether a password
// may be sent at all.
function connectionErrors(
  dbType: DbType,
  core: ConnectionCoreForm,
  settings: ConnectionSettingsForm,
  { mode, baseline, passwordSet, stored }: ConnectionErrorContext,
): ConnectionErrors {
  return {
    secret: connectionCoreSecretError(dbType, core, { httpScheme: settings.httpScheme, passwordSet, stored }),
    settings: editedSettingsErrors(dbType, settings, baseline, REQUIRED_MESSAGE),
    missing: connectionCoreMissing(dbType, core, mode, REQUIRED_MESSAGE, settings.authType),
  }
}

function hasConnectionErrors(errors: ConnectionErrors): boolean {
  return (
    !!errors.secret ||
    Object.keys(errors.settings).length > 0 ||
    Object.keys(errors.missing).length > 0
  )
}

/**
 * After a refused submit, move focus to the first flagged control once the
 * render that marks it has landed: in a long dialog the
 * message could sit below the fold with nothing pointing at it.
 */
function focusFirstInvalidSoon(root: HTMLElement | null) {
  if (!root) return
  requestAnimationFrame(() => focusFirstInvalid(root))
}

export default function DataSourcesPage() {
  const { dsId } = useParams<{ dsId?: string }>()
  return <ConnectionsTab openDsId={dsId} />
}

function ConnectionsTab({ openDsId }: { openDsId?: string }) {
  const navigate = useNavigate()
  const location = useLocation()
  const qc = useQueryClient()
  const [showForm, setShowForm] = useState(false)
  const [editingDs, setEditingDs] = useState<DataSource | null>(null)
  const editingDsIdRef = useRef<string | null>(null)
  const { confirm, dialog } = useConfirm()
  // Validation errors shown after a submit attempt; cleared as the user edits.
  const [createErrors, setCreateErrors] = useState<ConnectionErrors>(NO_CONNECTION_ERRORS)
  const [editErrors, setEditErrors] = useState<ConnectionErrors>(NO_CONNECTION_ERRORS)
  const [editNameError, setEditNameError] = useState<string | null>(null)
  const [createNameError, setCreateNameError] = useState<string | null>(null)
  const createFormRef = useRef<HTMLFormElement>(null)
  const editFormRef = useRef<HTMLFormElement>(null)
  // The inputs the last Create / Save was sent with, so a server refusal is
  // only pinned to a field until that field changes.
  const [createSentKey, setCreateSentKey] = useState<string | null>(null)
  const [editSentKey, setEditSentKey] = useState<string | null>(null)

  const [name, setName] = useState('')
  const [dbType, setDbType] = useState<DbType>('clickhouse')
  const [core, setCore] = useState<ConnectionCoreForm>(EMPTY_CONNECTION_CORE_FORM)
  const patchCore = (patch: Partial<ConnectionCoreForm>) => {
    setCore((prev) => ({ ...prev, ...patch }))
    setCreateErrors(NO_CONNECTION_ERRORS)
  }
  const [settings, setSettings] = useState<ConnectionSettingsForm>(EMPTY_CONNECTION_SETTINGS_FORM)
  const patchSettings = (patch: Partial<ConnectionSettingsForm>) => {
    setSettings((prev) => ({ ...prev, ...patch }))
    setCreateErrors(NO_CONNECTION_ERRORS)
  }

  const handleDbTypeChange = (value: DbType) => {
    const nextDefault = DB_TYPE_OPTIONS.find((o) => o.value === value)?.defaultPort
    setDbType(value)
    // Only auto-update the port if the user hasn't typed their own. Compared
    // with EVERY adapter's default, not just the previous type's: BigQuery has
    // no port, so Postgres → BigQuery → ClickHouse used to keep 5432 and the
    // test failed like a network problem.
    const portIsADefault = !core.port || DB_TYPE_OPTIONS.some((o) => o.defaultPort === core.port)
    if (nextDefault && portIsADefault) {
      patchCore({ port: nextDefault })
    }
  }

  const [editName, setEditName] = useState('')
  const [editCore, setEditCore] = useState<ConnectionCoreForm>(EMPTY_CONNECTION_CORE_FORM)
  const patchEditCore = (patch: Partial<ConnectionCoreForm>) => {
    setEditCore((prev) => ({ ...prev, ...patch }))
    setEditErrors(NO_CONNECTION_ERRORS)
  }
  const [editSettings, setEditSettings] = useState<ConnectionSettingsForm>(
    EMPTY_CONNECTION_SETTINGS_FORM,
  )
  const patchEditSettings = (patch: Partial<ConnectionSettingsForm>) => {
    setEditSettings((prev) => ({ ...prev, ...patch }))
    setEditErrors(NO_CONNECTION_ERRORS)
  }

  // Every source with a test in flight. One shared id let testing A then B
  // re-enable A's button mid-test, and A's finish re-enabled B's.
  const [testingIds, setTestingIds] = useState<ReadonlySet<string>>(() => new Set())
  // Owner of the organization the app acts in, not of the default one.
  const canManageDataSources = useIsOwner()
  // A public demo connects to no warehouse of one's own.
  const publicDemo = usePublicDemo()
  const canAddConnection = canManageDataSources && !publicDemo

  const dataSourcesQuery = useQuery({
    queryKey: dataSourcesKey(),
    queryFn: () => dataSourcesApi.list(),
  })
  const dataSources = dataSourcesQuery.data ?? EMPTY_DATA_SOURCES

  // The create body, shared by Create and by Test connection, so the test
  // probes exactly what Create would store.
  const buildCreatePayload = () => {
    const connectionSettings = buildConnectionSettings(dbType, settings)
    return {
      name: name.trim(),
      db_type: dbType,
      ...buildCoreCreatePayload(dbType, core),
      ...(connectionSettings ? { connection_settings: connectionSettings } : {}),
    }
  }

  // A save that answers after its dialog was closed must not close or clear
  // whatever draft is open by then.
  const { begin: beginCreate, cancel: cancelCreate } = useRequestScope('data-source-create')
  const { begin: beginUpdate, cancel: cancelUpdate } = useRequestScope('data-source-edit')

  // Create and update render their error inside their dialog.
  const createMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: () => dataSourcesApi.create(buildCreatePayload()),
    // A refusal may now mark a control, which then takes focus like a
    // client-side one does.
    onError: () => focusFirstInvalidSoon(createFormRef.current),
    onMutate: beginCreate,
    onSuccess: (created, _variables, ticket) => {
      if (ticket.isCurrent()) resetForm()
      // Arrived from the Get-started checklist: the next step is one click
      // away rather than a trip back to Overview (#250).
      const onboarding = parseOnboardingReturn(location.pathname, location.search)
      if (onboarding?.step === 'source') {
        const scansHref = onboardingStepHref(projectPath(currentOrgSlug(), onboarding.slug, '/scans'), 'scan', onboarding.slug)
        toast.success(`Data source "${created.name}" connected`, {
          action: { label: 'Next: Run a catalog + monitoring scan', onClick: () => navigate(scansHref) },
        })
      }
      // Tested again the moment it is saved, so the card shows its health right
      // away instead of "unverified" until the first scan.
      void qc
        .invalidateQueries({ queryKey: dataSourcesKey() })
        .then(() => handleTest(created.id))
    },
  })

  const updateMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: ({ id }: { id: string; retest: boolean }) => {
      const editDbType = editingDs?.db_type
      if (!editDbType) throw new Error('No data source is being edited')
      // A demo source has nothing to configure but its name: the server
      // supplies its connection and timeout, whatever the row says.
      if (isDemoSource(editingDs)) {
        return dataSourcesApi.update(id, { name: editName.trim() })
      }
      const connectionSettings = buildConnectionSettings(editDbType, editSettings)
      return dataSourcesApi.update(id, {
        name: editName.trim(),
        // Branches on the warehouse exactly like the create payload does:
        // BigQuery gets no port and no username, and the secret is only sent
        // when the operator typed a new one.
        ...buildCoreUpdatePayload(editDbType, editCore),
        ...(connectionSettings ? { connection_settings: connectionSettings } : {}),
      })
    },
    onError: () => focusFirstInvalidSoon(editFormRef.current),
    onMutate: beginUpdate,
    onSuccess: (_saved, { id, retest }, ticket) => {
      if (ticket.isCurrent()) closeEdit()
      // A changed host, credential or TLS setting is re-tested right away, so
      // the card never keeps a "healthy" earned by the old connection.
      const refreshed = qc.invalidateQueries({ queryKey: dataSourcesKey() })
      if (retest) void refreshed.then(() => handleTest(id))
    },
  })

  // Delete renders its error on the card it failed for, like scan delete/run
  // failures do on the Scans page, so the global toast stays quiet.
  const deleteMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (id: string) => dataSourcesApi.del(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: dataSourcesKey() }),
  })
  // Stable (the observer binds it once), so the edit-form callback can depend on it.
  const resetUpdate = updateMut.reset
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

  const populateEditForm = useCallback((ds: DataSource) => {
    if (editingDsIdRef.current === ds.id) return
    editingDsIdRef.current = ds.id
    // A failure from another source's save must not greet this one.
    cancelUpdate()
    resetUpdate()
    setEditErrors(NO_CONNECTION_ERRORS)
    setEditNameError(null)
    setEditingDs(ds)
    setEditName(ds.name)
    // Neither helper prefills a secret: the API returns `password_set` /
    // `sslkey_set` booleans, never the credential itself.
    setEditCore(dataSourceToCoreForm(ds))
    setEditSettings(connectionSettingsToForm(ds.connection_settings))
  }, [cancelUpdate, resetUpdate])

  // The open form follows its row, so that a save answering after the dialog was
  // reopened is not reverted by the next one: untouched fields adopt the new
  // values, edited ones stay. Adjusted during render, not in an effect.
  const editingRow = editingDs ? dataSources.find((d) => d.id === editingDs.id) : undefined
  if (editingDs && editingRow && editingRow !== editingDs) {
    setEditingDs(editingRow)
    if (editName === editingDs.name) setEditName(editingRow.name)
    setEditCore(rebaseDraft(editCore, dataSourceToCoreForm(editingDs), dataSourceToCoreForm(editingRow)))
    setEditSettings(
      rebaseDraft(
        editSettings,
        connectionSettingsToForm(editingDs.connection_settings),
        connectionSettingsToForm(editingRow.connection_settings),
      ),
    )
  }

  const startEdit = useCallback((ds: DataSource) => {
    populateEditForm(ds)
    navigate(settingsPath(`/settings/data-sources/${ds.id}`), { replace: true })
  }, [navigate, populateEditForm])

  // Every caller has already settled the draft: the dialog guard asked, or
  // there was nothing to ask about, or it was just saved. LEAVE_CONFIRMED tells
  // the settings shell's blocker so, or it would ask a second time.
  const closeEdit = () => {
    cancelUpdate()
    editingDsIdRef.current = null
    setEditingDs(null)
    // Drop the typed secret and any stale error with the dialog, rather than
    // keeping a pasted key in memory until the next edit opens.
    setEditCore(EMPTY_CONNECTION_CORE_FORM)
    setEditSettings(EMPTY_CONNECTION_SETTINGS_FORM)
    setEditErrors(NO_CONNECTION_ERRORS)
    setEditNameError(null)
    resetUpdate()
    navigate(settingsPath('/settings/data-sources'), { replace: true, state: LEAVE_CONFIRMED })
  }

  useEffect(() => {
    if (!openDsId) {
      if (editingDsIdRef.current) {
        cancelUpdate()
        editingDsIdRef.current = null
        setEditingDs(null)
      }
      return
    }

    if (openDsId && !canManageDataSources) {
      navigate(settingsPath('/settings/data-sources'), { replace: true })
      return
    }

    if (openDsId && dataSources.length > 0) {
      const ds = dataSources.find((d: DataSource) => d.id === openDsId)
      if (ds) populateEditForm(ds)
    }
  }, [openDsId, dataSources, populateEditForm, canManageDataSources, navigate, cancelUpdate])

  // Test connection before saving: the unsaved config goes to the
  // server, which probes it and stores nothing. The answer is for the inputs it
  // was run with, so it is hidden as soon as any of them changes.
  const draftKey = JSON.stringify({ dbType, core, settings })
  const draftTestMut = useMutation({
    meta: SILENT_ERROR_META,
    // `key` names the inputs the answer is for.
    mutationFn: ({ payload }: { key: string; payload: ReturnType<typeof buildCreatePayload> }) =>
      dataSourcesApi.testDraft(payload),
    onError: () => focusFirstInvalidSoon(createFormRef.current),
  })
  const draftTestShown = draftTestMut.variables?.key === draftKey && !draftTestMut.isPending
  const testDraft = () => {
    const errors = connectionErrors(dbType, core, settings, CREATE_CONTEXT)
    setCreateErrors(errors)
    if (hasConnectionErrors(errors)) {
      focusFirstInvalidSoon(createFormRef.current)
      return
    }
    draftTestMut.mutate({ key: draftKey, payload: buildCreatePayload() })
  }

  // A 422 from Create or Test, split onto the controls it names: it
  // used to arrive as "host: String should have at least 1 character; …" at the
  // foot of the dialog with nothing marked. Like the test answer, a field
  // refusal belongs to the inputs it was sent with and clears once they change.
  const createServer = serverCoreErrors(
    createMut.isError ? createMut.error : null,
    dbType,
    REQUIRED_MESSAGE,
  )
  const draftServer = serverCoreErrors(
    draftTestShown && draftTestMut.isError ? draftTestMut.error : null,
    dbType,
    REQUIRED_MESSAGE,
  )
  const createMissing: CoreMissing = {
    ...draftServer.fields,
    ...(createSentKey === draftKey ? createServer.fields : {}),
    ...createErrors.missing,
  }
  // Settings too: a refusal can be about the two together (a Trino password
  // and the HTTP scheme).
  const editKey = JSON.stringify({ editCore, editSettings })
  const editServer = serverCoreErrors(
    updateMut.isError ? updateMut.error : null,
    editingDs?.db_type ?? 'clickhouse',
    REQUIRED_MESSAGE,
  )
  const editMissing: CoreMissing = {
    ...(editSentKey === editKey ? editServer.fields : {}),
    ...editErrors.missing,
  }

  const resetForm = () => {
    cancelCreate()
    setShowForm(false)
    setName('')
    setCreateNameError(null)
    setDbType('clickhouse')
    setCore(EMPTY_CONNECTION_CORE_FORM)
    setSettings(EMPTY_CONNECTION_SETTINGS_FORM)
    setCreateErrors(NO_CONNECTION_ERRORS)
    // Opening "New data source" after a failed attempt showed the old error.
    createMut.reset()
    draftTestMut.reset()
  }

  const submitCreate = () => {
    const errors = connectionErrors(dbType, core, settings, CREATE_CONTEXT)
    const nameError = name.trim() ? null : REQUIRED_MESSAGE
    setCreateErrors(errors)
    setCreateNameError(nameError)
    if (nameError || hasConnectionErrors(errors)) {
      focusFirstInvalidSoon(createFormRef.current)
      return
    }
    setCreateSentKey(draftKey)
    createMut.mutate()
  }

  const submitEdit = () => {
    if (!editingDs) return
    // The form is `noValidate`; this catches an empty name and a name of
    // spaces, which the backend would otherwise answer with a raw 422.
    if (!editName.trim()) {
      setEditNameError('Enter a name.')
      focusFirstInvalidSoon(editFormRef.current)
      return
    }
    setEditNameError(null)
    if (isDemoSource(editingDs)) {
      updateMut.mutate({ id: editingDs.id, retest: false })
      return
    }
    const baseline = connectionSettingsToForm(editingDs.connection_settings)
    const errors = connectionErrors(editingDs.db_type, editCore, editSettings, {
      mode: 'edit',
      baseline,
      passwordSet: editingDs.password_set,
      stored: { host: editingDs.host, port: editingDs.port },
    })
    setEditErrors(errors)
    if (hasConnectionErrors(errors)) {
      focusFirstInvalidSoon(editFormRef.current)
      return
    }
    const settingsChanged = JSON.stringify(editSettings) !== JSON.stringify(baseline)
    setEditSentKey(editKey)
    updateMut.mutate({
      id: editingDs.id,
      retest: settingsChanged || coreConnectionChanged(editingDs, editCore),
    })
  }

  // One stray overlay click or Escape used to throw away a pasted service-account
  // key or PEM certificate. Both dialogs now ask first while they hold
  // anything the user typed (<Dialog dirty>); Cancel goes through DialogFormFooter, so it
  // asks too, since it is the same loss. Cancel is disabled while a save is
  // pending (kit behaviour); Escape and an overlay click still close the dialog.
  const createDirty = useDirtySinceOpen(showForm, { name, dbType, core, settings })
  // Against the row, not a snapshot taken on open: the form moves with the row.
  const editDirty =
    !!editingDs &&
    !sameValue(
      { editName, editCore, editSettings },
      {
        editName: editingDs.name,
        editCore: dataSourceToCoreForm(editingDs),
        editSettings: connectionSettingsToForm(editingDs.connection_settings),
      },
    )
  // The edit dialog has a URL of its own, so browser Back closes it without
  // any of the dialog's close requests running. Registering the draft with the
  // settings shell puts Back (and every other way out of this URL) behind the
  // shell's blocker as well.
  const { registerUnsaved } = useUnsavedChanges()
  const editingId = editingDs?.id
  useEffect(() => {
    registerUnsaved(
      editDirty && editingId
        ? { keptBy: path => path === `data-sources/${editingId}`, message: UNSAVED_CHANGES_MESSAGE }
        : null,
    )
    return () => registerUnsaved(null)
  }, [editDirty, editingId, registerUnsaved])

  const healthyCount = dataSources.filter(
    (ds) => ds.last_test_status === 'success' && !isHealthCheckStale(ds),
  ).length
  // A stale "healthy" check renders amber on its card, so it counts here too;
  // the header read "Warnings 0" above amber cards.
  const warningCount = dataSources.filter(
    (ds) => ds.last_test_status === 'failed' || isHealthCheckStale(ds),
  ).length
  /* Nothing numeric is claimed before the fetch settles: `dataSources` defaults
     to [], so a cold load would otherwise report "Data sources 0 / Healthy 0" as
     if those were measurements. ScansTab holds its 24h KPI at "—" for the same
     reason. */
  const statsPending = dataSourcesQuery.isLoading

  return (
    <div className="space-y-5">
      {dialog}

      {/* Compact stats header (page title comes from the Settings tab bar).
          It wraps, and is never right-aligned: a non-wrapping `justify-end` row
          overflowed off the LEFT edge at 375px, where nothing can scroll to it,
          and "Data sources" read as "TIONS". */}
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
        {/* Full width on a phone, as page stats are under a PageHeader, so
            "New data source" always wraps under the strip rather than beside
            whichever stat happened to fit. */}
        <MiniStatStrip boxed className="max-sm:w-full">
          {/* Pending values are a skeleton with no tone (#237). */}
          <MiniStat
            label="Data sources"
            value={statsPending ? <StatValueSkeleton /> : String(dataSources.length)}
          />
          <MiniStat
            label="Healthy"
            value={statsPending ? <StatValueSkeleton /> : String(healthyCount)}
            // No "up" delta: it read "Healthy 2 · up", a trend the page never
            // measured.
            tone={statsPending || healthyCount === 0 ? undefined : 'success'}
            pulse={!statsPending && healthyCount > 0}
          />
          <MiniStat
            label="Warnings"
            value={statsPending ? <StatValueSkeleton /> : String(warningCount)}
            // Amber, not red: a stale check is "re-test to confirm", and red above
            // scans that all succeed read as an outage.
            tone={!statsPending && warningCount > 0 ? 'warning' : 'neutral'}
          />
        </MiniStatStrip>
        {canAddConnection && (
          // Marked for the `c` shortcut, which otherwise looks for "New …".
          <Button onClick={() => setShowForm(true)} size="sm" className="max-sm:h-10" data-create-action="">
            <Plus className="h-3.5 w-3.5" />
            New data source
          </Button>
        )}
      </div>

      {/* Create dialog */}
      <Dialog open={showForm} dirty={createDirty} onOpenChange={(v) => { if (!v) resetForm() }}>
        <DialogContent className="sm:max-w-lg">
          {/* noValidate: every empty required field is flagged inline on
              submit, not by the browser's bubble on the first one.
              DialogBody scrolls; the title and actions stay in view. */}
          <form
            ref={createFormRef}
            noValidate
            className="flex min-h-0 flex-col gap-4"
            onSubmit={(e) => { e.preventDefault(); submitCreate() }}
          >
            <DialogHeader>
              <DialogTitle>New data source</DialogTitle>
            </DialogHeader>
            <DialogBody className="grid gap-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div className="grid gap-2 sm:col-span-2">
                  <Label htmlFor="ds-name">Name</Label>
                  <Input
                    id="ds-name"
                    value={name}
                    onChange={(e) => {
                      setName(e.target.value)
                      setCreateNameError(null)
                    }}
                    aria-required
                    // Follows the type, so BigQuery is not offered "Production ClickHouse".
                    placeholder={examplePlaceholder(`Production ${dbTypeLabel(dbType)}`)}
                    {...invalidAria('ds-name', createNameError)}
                  />
                  <FieldError inputId="ds-name" message={createNameError} />
                </div>
                <div className="grid gap-2">
                  <Label htmlFor="ds-type">Type</Label>
                  <NativeSelect
                    id="ds-type"
                    width="fill"
                    value={dbType}
                    onChange={(value) => handleDbTypeChange(value as DbType)}
                    options={DB_TYPE_PICKER_OPTIONS}
                  />
                </div>
              </div>
              <DbTypePreviewNote dbType={dbType} />
              <ConnectionCoreFields
                idPrefix="ds"
                dbType={dbType}
                value={core}
                onChange={patchCore}
                mode="create"
                secretError={createErrors.secret}
                databricksAuth={settings.authType}
                missing={createMissing}
              />
              <ConnectionSettingsFields
                idPrefix="ds"
                dbType={dbType}
                value={settings}
                onChange={patchSettings}
                errors={createErrors.settings}
              />
              {/* Only what no control can show; field refusals sit under their field. */}
              {createServer.rest && (
                <p role="alert" className="text-body text-destructive">{createServer.rest}</p>
              )}
              {draftTestShown && draftTestMut.data && (
                <p
                  role="status"
                  className={draftTestMut.data.success ? 'text-body text-success' : 'text-body text-destructive'}
                >
                  {draftTestMut.data.message}
                </p>
              )}
              {draftServer.rest && (
                <p role="alert" className="text-body text-destructive">
                  {draftServer.rest}
                </p>
              )}
            </DialogBody>
            <DialogFormFooter
              onCancel={resetForm}
              submitLabel="Create data source"
              pendingLabel="Creating…"
              pending={createMut.isPending}
              leading={
                <Button type="button" variant="outline" className="text-foreground" onClick={testDraft} disabled={draftTestMut.isPending}>
                  {draftTestMut.isPending ? 'Testing…' : 'Test connection'}
                </Button>
              }
            />
          </form>
        </DialogContent>
      </Dialog>

      {/* Edit dialog */}
      <Dialog open={!!editingDs} dirty={editDirty} onOpenChange={(v) => { if (!v) closeEdit() }}>
        <DialogContent className="sm:max-w-lg">
          <form
            ref={editFormRef}
            noValidate
            className="flex min-h-0 flex-col gap-4"
            onSubmit={(e) => { e.preventDefault(); submitEdit() }}
          >
            <DialogHeader>
              <DialogTitle>Edit data source</DialogTitle>
            </DialogHeader>
            <DialogBody className="grid gap-4">
              <div className="grid gap-2">
                <Label htmlFor="edit-ds-name">Name</Label>
                <Input
                  id="edit-ds-name"
                  value={editName}
                  onChange={(e) => {
                    setEditName(e.target.value)
                    setEditNameError(null)
                  }}
                  aria-required
                  {...invalidAria('edit-ds-name', editNameError)}
                />
                <FieldError inputId="edit-ds-name" message={editNameError} announce />
              </div>
              {editingDs && (
                <>
                  {isDemoSource(editingDs) ? (
                    <p className="text-body text-fg-tertiary">
                      Demo sources read built-in sample data; there is no connection or timeout to configure.
                    </p>
                  ) : (
                    <>
                      <ConnectionCoreFields
                        idPrefix="edit-ds"
                        dbType={editingDs.db_type}
                        value={editCore}
                        onChange={patchEditCore}
                        mode="edit"
                        secretSet={editingDs.password_set}
                        secretError={editErrors.secret}
                        databricksAuth={editSettings.authType}
                        missing={editMissing}
                      />
                      <ConnectionSettingsFields
                        idPrefix="edit-ds"
                        dbType={editingDs.db_type}
                        value={editSettings}
                        onChange={patchEditSettings}
                        sslkeySet={editingDs.connection_settings?.sslkey_set ?? false}
                        errors={editErrors.settings}
                      />
                    </>
                  )}
                </>
              )}
              {editServer.rest && (
                <p className="text-body text-destructive">{editServer.rest}</p>
              )}
            </DialogBody>
            <DialogFormFooter onCancel={closeEdit} pending={updateMut.isPending} />
          </form>
        </DialogContent>
      </Dialog>

      {dataSourcesQuery.isLoading && (
        <div className="grid gap-3" aria-busy="true" aria-label="Loading data sources">
          {[0, 1, 2].map((index) => (
            <Skeleton key={index} className="h-[132px] rounded-lg" />
          ))}
        </div>
      )}

      {dataSourcesQuery.isError && (
        <ErrorState
          title="Failed to load data sources"
          description="The page could not fetch your data sources from the backend."
          error={dataSourcesQuery.error}
          onRetry={() => { void dataSourcesQuery.refetch() }}
        />
      )}

      {/* isSuccess, not !isError: an in-flight fetch also has zero rows, and
          offering "Add a data source" to someone who already has
          connections is a claim the page cannot yet make. */}
      {dataSourcesQuery.isSuccess && dataSources.length === 0 && (
        <EmptyState
          icon={Database}
          title="No data sources"
          description={
            publicDemo
              ? 'This public demo runs on its demo projects; it connects to no data source of your own.'
              : canManageDataSources
                ? 'Add a data source to start scanning for events.'
                : 'Data sources are managed by organization owners and admins.'
          }
          action={canAddConnection ? (
            <Button onClick={() => setShowForm(true)}>
              <Plus className="h-3.5 w-3.5" />
              New data source
            </Button>
          ) : undefined}
        />
      )}

      {!dataSourcesQuery.isError && dataSources.length > 0 && (
        <div className="grid gap-3">
          {dataSources.map((ds) => (
            <DataSourceCard
              key={ds.id}
              ds={ds}
              testing={testingIds.has(ds.id)}
              canManage={canManageDataSources}
              onTest={() => handleTest(ds.id)}
              onEdit={() => startEdit(ds)}
              onDelete={() => { void handleDelete(ds) }}
              deleteError={
                failedDeleteId === ds.id ? getErrorMessage(deleteMut.error) : undefined
              }
            />
          ))}
        </div>
      )}
    </div>
  )
}

function DataSourceCard({
  ds,
  testing,
  canManage,
  onTest,
  onEdit,
  onDelete,
  deleteError,
}: {
  ds: DataSource
  testing: boolean
  canManage: boolean
  onTest: () => void
  onEdit: () => void
  onDelete: () => void
  /** Why the last delete of this source failed, shown on the card itself. */
  deleteError?: string
}) {
  const lastTestAt = ds.last_test_at
  const lastSeenAt = dataSourceLastSeenAt(ds)
  const stale = isHealthCheckStale(ds)
  // Canonical {label, tone} from the status lexicon: a failed test reads red
  // (an error — matching the inline failure banner below), a stale "healthy"
  // check reads amber. Keeps this card in step with the overview list.
  const health = dataSourceHealthLexeme(ds.last_test_status, stale)
  const statusTone = health.tone
  const statusLabel = health.label
  // One health indicator and one type marker per card. A card used
  // to carry a dot, a health chip AND the last-test row (three health
  // markers), plus a "synthetic" type chip next to the Synthetic badge. The
  // last-test row now leads with the health word; the chip only stands in
  // when there is no row (an untested source).
  const hasTestRow = !!(ds.last_test_status && ds.last_test_message)
  // A failed test or a stale "healthy" check reads "Re-test" on the footer's
  // one Test button. The banner used to repeat Re-test and Edit connection
  // above the same footer's Test and Edit.
  const needsRecovery = stale || ds.last_test_status === 'failed'
  // BigQuery has no port (the adapter deletes it) and no username, so the usual
  // host:port/database summary would print a meaningless ":8123". It is a
  // project and a dataset.
  const isBigQuery = ds.db_type === 'bigquery'
  // Databricks and Snowflake are always port 443, so the summary is the
  // workspace (account) and catalog (database).
  const isDatabricks = ds.db_type === 'databricks'
  const isSnowflake = ds.db_type === 'snowflake'
  // Athena likewise: the host is the AWS region, the database a Glue database,
  // and the "username" an access key ID, which is not shown as a chip.
  const isAthena = ds.db_type === 'athena'
  // Non-owners get the connection redacted server-side, so
  // host/port/database_name arrive blank and this summary would render as a
  // bare ":0/". Keyed off the payload rather than the viewer's
  // role on purpose: the response is the ground truth for what we were allowed
  // to see, so this stays correct if the redaction rule changes.
  const connectionRedacted = !ds.host
  const connectionLabel =
    isBigQuery || isDatabricks || isSnowflake || isAthena
      ? `${ds.host}/${ds.database_name}`
      : `${ds.host}:${ds.port}/${ds.database_name}`
  const secretLabel = isBigQuery
    ? 'Service account key set'
    : isDatabricks
      ? 'Token set'
      : isSnowflake
        ? 'Password or key set'
        : isAthena
          ? 'Secret access key set'
          : 'Password set'

  return (
    // A card in the page, on the page's surface: --bg-elevated is for
    // floating layers now. The one card radius.
    <div
      className="flex flex-col overflow-hidden rounded-card border border-border bg-surface transition-colors hover:border-[var(--border-strong)]"
    >
      <div className="flex items-start gap-3 p-3.5">
        {/* The warehouse glyph the Scans pages use for this source, not the
            first two letters of its type ("SY", "CL"), which meant nothing.
            The type itself is named in the chip row below. */}
        <SrcIcon dbType={ds.db_type} size={36} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="truncate text-body font-semibold">{ds.name}</span>
          </div>
          {/* A demo warehouse's address is the server's, not the row's: the
              summary read "synthetic:0/synthetic". */}
          {!connectionRedacted && !isDemoSource(ds) && (
            <div
              className="mono mt-0.5 truncate text-caption text-fg-tertiary"
              title={connectionLabel}
            >
              {connectionLabel}
            </div>
          )}
        </div>
        {ds.password_set && (
          <span title={secretLabel} className="text-fg-tertiary">
            <Lock className="h-3.5 w-3.5" />
          </span>
        )}
      </div>

      <div
        className="flex flex-wrap items-center gap-1.5 border-t px-3.5 py-2.5 border-border-subtle"
      >
        {!hasTestRow && (
          <Chip tone={statusTone} size="xs">
            {statusLabel}
          </Chip>
        )}
        {/* The warehouse by name ("ClickHouse"), not its wire id. */}
        {isDemoSource(ds) ? <DemoSourceBadge source={ds} /> : (
          // Not when the card is already titled with the engine's name.
          dbTypeLabel(ds.db_type).toLowerCase() !== ds.name.trim().toLowerCase() && (
            <Chip size="xs">{dbTypeLabel(ds.db_type)}</Chip>
          )
        )}
        <DbTypePreviewChip dbType={ds.db_type} />
        {/* A late source or an overdue scan reading it (F16, #269). */}
        <DataSourceFreshnessChip ds={ds} />
        {ds.username && !isAthena && <Chip size="xs">{ds.username}</Chip>}
        {/* A demo source's timeout is the server's, not the row's, so it shows none. */}
        {ds.timeout_seconds != null && !isDemoSource(ds) && (
          <Chip size="xs">timeout {ds.timeout_seconds}s</Chip>
        )}
        {/* What reads this source, each scan a link to its page, so the
            delete's reach shows before its confirm. */}
        <UsedByScans ds={ds} />
        <div className="flex-1" />
        {/* A relative time is not code: sans + tabular digits. */}
        {/* Labelled: two bare relative times on one card (this and the last
            test's) could not be told apart. */}
        <span className="tnum text-micro text-fg-tertiary">
          Edited {formatRelativeTime(ds.updated_at)}
        </span>
      </div>

      {hasTestRow && (
        <div
          className={cn(
            'border-t border-border-subtle text-caption',
            stale
              ? 'bg-warning-soft text-warning'
              : ds.last_test_status === 'success'
                ? 'bg-success-soft text-success'
                : 'bg-danger-soft text-danger',
          )}
        >
          <div className="flex items-center gap-1.5 px-3.5 py-2">
            {stale ? (
              <Clock className="h-3 w-3 shrink-0" />
            ) : ds.last_test_status === 'success' ? (
              <CheckCircle2 className="h-3 w-3 shrink-0" />
            ) : (
              <XCircle className="h-3 w-3 shrink-0" />
            )}
            <span className="shrink-0 font-semibold">{statusLabel}</span>
            <span aria-hidden="true">·</span>
            <span className="truncate" title={stale ? ds.last_test_message ?? undefined : undefined}>
              {stale && lastSeenAt ? `Last tested or scanned ${formatDate(new Date(lastSeenAt).toISOString())}` : ds.last_test_message}
            </span>
            {lastTestAt && (
              <span
                className="tnum ml-auto shrink-0 text-micro text-fg-tertiary"
              >
                {stale ? 're-test to confirm' : `Tested ${formatRelativeTime(lastTestAt)}`}
              </span>
            )}
          </div>
        </div>
      )}

      {deleteError && (
        <p
          role="alert"
          className="border-t px-3.5 py-2 text-caption border-border-subtle text-danger bg-danger-soft"
        >
          Could not delete {ds.name}: {deleteError}
        </p>
      )}

      {canManage && (
        <div
          className="flex items-center gap-1 border-t px-2.5 py-2 border-border-subtle bg-bg-sunken"
        >
          <Button variant="ghost" size="sm" className="max-sm:h-10" onClick={onTest} disabled={testing}>
            <Plug className="h-3 w-3" />
            {testing ? 'Testing…' : needsRecovery ? 'Re-test' : 'Test'}
          </Button>
          <Button variant="ghost" size="sm" className="max-sm:h-10" onClick={onEdit}>
            <Pencil className="h-3 w-3" />
            Edit
          </Button>
          <div className="flex-1" />
          <IconButton
            variant="ghost"
            className="text-fg-tertiary hover:text-destructive max-sm:size-10"
            onClick={onDelete}
            label={`Delete data source ${ds.name}`}
          >
            <Trash2 aria-hidden="true" className="h-3.5 w-3.5" />
          </IconButton>
        </div>
      )}
    </div>
  )
}
