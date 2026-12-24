import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { toast } from 'sonner'
import { onboardingStepHref, parseOnboardingReturn } from '@/components/onboarding-steps'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { dataSourcesApi } from '@/api/dataSources'
import { useRequestScope } from '@/hooks/useRequestScope'
import { rebaseDraft, sameValue } from '@/lib/draftRebase'
import { useConfirm } from '@/hooks/useConfirm'
import { UNSAVED_CHANGES_MESSAGE, useDirtySinceOpen } from '@/hooks/useUnsavedChangesGuard'
import { LEAVE_CONFIRMED, useUnsavedChanges } from '@/components/settings/unsaved-changes'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import type { DataSource, DbType } from '@/types'
import { DB_TYPE_OPTIONS } from '@/types'
import { Button } from '@/components/ui/button'
import {
  EMPTY_CONNECTION_CORE_FORM,
  buildCoreCreatePayload,
  buildCoreUpdatePayload,
  coreConnectionChanged,
  dataSourceToCoreForm,
  serverCoreErrors,
  type ConnectionCoreForm,
  type CoreMissing,
} from '@/components/data-sources/connection-core'
import { REQUIRED_MESSAGE } from '@/components/forms/validation'
import {
  EMPTY_CONNECTION_SETTINGS_FORM,
  buildConnectionSettings,
  connectionSettingsToForm,
  type ConnectionSettingsForm,
} from '@/components/data-sources/connection-settings'
import { EmptyState } from '@/components/empty-state'
import { ErrorState } from '@/components/error-state'
import { Skeleton } from '@/components/ui/skeleton'
import { isDemoSource } from '@/components/onboarding-utils'
import { Database, Plus } from 'lucide-react'
import { getErrorMessage } from '@/lib/utils'
import { dataSourcesKey } from '@/lib/queryKeys'
import { useIsOwner } from '@/lib/permissions'
import { usePublicDemo } from '@/lib/deploymentMode'
import { currentOrgSlug, projectPath, settingsPath } from '@/lib/navigation'
import { DataSourceCard } from './data-sources-parts/DataSourceCard'
import { CreateDataSourceDialog, EditDataSourceDialog } from './data-sources-parts/DataSourceDialogs'
import { DataSourcesStatsHeader } from './data-sources-parts/DataSourcesStatsHeader'
import { useDataSourceActions } from './data-sources-parts/useDataSourceActions'
import {
  CREATE_CONTEXT,
  EMPTY_DATA_SOURCES,
  NO_CONNECTION_ERRORS,
  connectionErrors,
  focusFirstInvalidSoon,
  hasConnectionErrors,
  type ConnectionErrors,
} from './data-sources-parts/dataSourceFormHelpers'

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

  const { testingIds, handleTest, handleDelete, failedDeleteId, deleteError } = useDataSourceActions(confirm)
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

  // Stable (the observer binds it once), so the edit-form callback can depend on it.
  const resetUpdate = updateMut.reset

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

  /* Nothing numeric is claimed before the fetch settles: `dataSources` defaults
     to [], so a cold load would otherwise report "Data sources 0 / Healthy 0" as
     if those were measurements. ScansTab holds its 24h KPI at "—" for the same
     reason. */
  const statsPending = dataSourcesQuery.isLoading

  return (
    <div className="space-y-5">
      {dialog}

      <DataSourcesStatsHeader
        dataSources={dataSources}
        statsPending={statsPending}
        canAddConnection={canAddConnection}
        onAdd={() => setShowForm(true)}
      />

      {/* Create dialog */}
      <CreateDataSourceDialog
        open={showForm}
        dirty={createDirty}
        formRef={createFormRef}
        name={name}
        onNameChange={(value) => {
          setName(value)
          setCreateNameError(null)
        }}
        nameError={createNameError}
        dbType={dbType}
        onDbTypeChange={handleDbTypeChange}
        core={core}
        onCoreChange={patchCore}
        settings={settings}
        onSettingsChange={patchSettings}
        errors={createErrors}
        missing={createMissing}
        createServerRest={createServer.rest}
        draftTestResult={draftTestShown ? draftTestMut.data : undefined}
        draftServerRest={draftServer.rest}
        draftTestPending={draftTestMut.isPending}
        onTestDraft={testDraft}
        createPending={createMut.isPending}
        onSubmit={submitCreate}
        onClose={resetForm}
      />

      {/* Edit dialog */}
      <EditDataSourceDialog
        editingDs={editingDs}
        dirty={editDirty}
        formRef={editFormRef}
        name={editName}
        onNameChange={(value) => {
          setEditName(value)
          setEditNameError(null)
        }}
        nameError={editNameError}
        core={editCore}
        onCoreChange={patchEditCore}
        settings={editSettings}
        onSettingsChange={patchEditSettings}
        errors={editErrors}
        missing={editMissing}
        serverRest={editServer.rest}
        pending={updateMut.isPending}
        onSubmit={submitEdit}
        onClose={closeEdit}
      />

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
                failedDeleteId === ds.id ? getErrorMessage(deleteError) : undefined
              }
            />
          ))}
        </div>
      )}
    </div>
  )
}
