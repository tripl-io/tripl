import type { RefObject } from 'react'
import type { DataSource, DbType } from '@/types'
import { dbTypeLabel } from '@/types'
import { Button } from '@/components/ui/button'
import { DialogFormFooter } from '@/components/forms/DialogFormFooter'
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
import { DB_TYPE_PICKER_OPTIONS } from '@/components/data-sources/db-type-picker'
import { DbTypePreviewNote } from '@/components/data-sources/db-type-preview'
import type { ConnectionCoreForm, CoreMissing } from '@/components/data-sources/connection-core'
import type { ConnectionSettingsForm } from '@/components/data-sources/connection-settings'
import { FieldError } from '@/components/forms/FieldError'
import { examplePlaceholder } from '@/components/forms/placeholders'
import { invalidAria } from '@/components/forms/validation'
import { isDemoSource } from '@/components/onboarding-utils'
import type { ConnectionErrors } from './dataSourceFormHelpers'

export function CreateDataSourceDialog({
  open,
  dirty,
  formRef,
  name,
  onNameChange,
  nameError,
  dbType,
  onDbTypeChange,
  core,
  onCoreChange,
  settings,
  onSettingsChange,
  errors,
  missing,
  createServerRest,
  draftTestResult,
  draftServerRest,
  draftTestPending,
  onTestDraft,
  createPending,
  onSubmit,
  onClose,
}: {
  open: boolean
  dirty: boolean
  formRef: RefObject<HTMLFormElement | null>
  name: string
  onNameChange: (value: string) => void
  nameError: string | null
  dbType: DbType
  onDbTypeChange: (value: DbType) => void
  core: ConnectionCoreForm
  onCoreChange: (patch: Partial<ConnectionCoreForm>) => void
  settings: ConnectionSettingsForm
  onSettingsChange: (patch: Partial<ConnectionSettingsForm>) => void
  errors: ConnectionErrors
  missing: CoreMissing
  createServerRest: string | null
  draftTestResult: { success: boolean; message: string } | undefined
  draftServerRest: string | null
  draftTestPending: boolean
  onTestDraft: () => void
  createPending: boolean
  onSubmit: () => void
  onClose: () => void
}) {
  return (
    <Dialog open={open} dirty={dirty} onOpenChange={(v) => { if (!v) onClose() }}>
      <DialogContent className="sm:max-w-lg">
        {/* noValidate: every empty required field is flagged inline on
            submit, not by the browser's bubble on the first one.
            DialogBody scrolls; the title and actions stay in view. */}
        <form
          ref={formRef}
          noValidate
          className="flex min-h-0 flex-col gap-4"
          onSubmit={(e) => { e.preventDefault(); onSubmit() }}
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
                  onChange={(e) => onNameChange(e.target.value)}
                  aria-required
                  // Follows the type, so BigQuery is not offered "Production ClickHouse".
                  placeholder={examplePlaceholder(`Production ${dbTypeLabel(dbType)}`)}
                  {...invalidAria('ds-name', nameError)}
                />
                <FieldError inputId="ds-name" message={nameError} />
              </div>
              <div className="grid gap-2">
                <Label htmlFor="ds-type">Type</Label>
                <NativeSelect
                  id="ds-type"
                  width="fill"
                  value={dbType}
                  onChange={(value) => onDbTypeChange(value as DbType)}
                  options={DB_TYPE_PICKER_OPTIONS}
                />
              </div>
            </div>
            <DbTypePreviewNote dbType={dbType} />
            <ConnectionCoreFields
              idPrefix="ds"
              dbType={dbType}
              value={core}
              onChange={onCoreChange}
              mode="create"
              secretError={errors.secret}
              databricksAuth={settings.authType}
              missing={missing}
            />
            <ConnectionSettingsFields
              idPrefix="ds"
              dbType={dbType}
              value={settings}
              onChange={onSettingsChange}
              errors={errors.settings}
            />
            {/* Only what no control can show; field refusals sit under their field. */}
            {createServerRest && (
              <p role="alert" className="text-body text-destructive">{createServerRest}</p>
            )}
            {draftTestResult && (
              <p
                role="status"
                className={draftTestResult.success ? 'text-body text-success' : 'text-body text-destructive'}
              >
                {draftTestResult.message}
              </p>
            )}
            {draftServerRest && (
              <p role="alert" className="text-body text-destructive">
                {draftServerRest}
              </p>
            )}
          </DialogBody>
          <DialogFormFooter
            onCancel={onClose}
            submitLabel="Create data source"
            pendingLabel="Creating…"
            pending={createPending}
            leading={
              <Button type="button" variant="outline" className="text-foreground" onClick={onTestDraft} disabled={draftTestPending}>
                {draftTestPending ? 'Testing…' : 'Test connection'}
              </Button>
            }
          />
        </form>
      </DialogContent>
    </Dialog>
  )
}

export function EditDataSourceDialog({
  editingDs,
  dirty,
  formRef,
  name,
  onNameChange,
  nameError,
  core,
  onCoreChange,
  settings,
  onSettingsChange,
  errors,
  missing,
  serverRest,
  pending,
  onSubmit,
  onClose,
}: {
  editingDs: DataSource | null
  dirty: boolean
  formRef: RefObject<HTMLFormElement | null>
  name: string
  onNameChange: (value: string) => void
  nameError: string | null
  core: ConnectionCoreForm
  onCoreChange: (patch: Partial<ConnectionCoreForm>) => void
  settings: ConnectionSettingsForm
  onSettingsChange: (patch: Partial<ConnectionSettingsForm>) => void
  errors: ConnectionErrors
  missing: CoreMissing
  serverRest: string | null
  pending: boolean
  onSubmit: () => void
  onClose: () => void
}) {
  return (
    <Dialog open={!!editingDs} dirty={dirty} onOpenChange={(v) => { if (!v) onClose() }}>
      <DialogContent className="sm:max-w-lg">
        <form
          ref={formRef}
          noValidate
          className="flex min-h-0 flex-col gap-4"
          onSubmit={(e) => { e.preventDefault(); onSubmit() }}
        >
          <DialogHeader>
            <DialogTitle>Edit data source</DialogTitle>
          </DialogHeader>
          <DialogBody className="grid gap-4">
            <div className="grid gap-2">
              <Label htmlFor="edit-ds-name">Name</Label>
              <Input
                id="edit-ds-name"
                value={name}
                onChange={(e) => onNameChange(e.target.value)}
                aria-required
                {...invalidAria('edit-ds-name', nameError)}
              />
              <FieldError inputId="edit-ds-name" message={nameError} announce />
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
                      value={core}
                      onChange={onCoreChange}
                      mode="edit"
                      secretSet={editingDs.password_set}
                      secretError={errors.secret}
                      databricksAuth={settings.authType}
                      missing={missing}
                    />
                    <ConnectionSettingsFields
                      idPrefix="edit-ds"
                      dbType={editingDs.db_type}
                      value={settings}
                      onChange={onSettingsChange}
                      sslkeySet={editingDs.connection_settings?.sslkey_set ?? false}
                      errors={errors.settings}
                    />
                  </>
                )}
              </>
            )}
            {serverRest && (
              <p className="text-body text-destructive">{serverRest}</p>
            )}
          </DialogBody>
          <DialogFormFooter onCancel={onClose} pending={pending} />
        </form>
      </DialogContent>
    </Dialog>
  )
}
