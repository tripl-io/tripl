import type { DataSource, DbType } from '@/types'
import {
  connectionCoreMissing,
  connectionCoreSecretError,
  type ConnectionCoreForm,
  type CoreMissing,
} from '@/components/data-sources/connection-core'
import {
  EMPTY_CONNECTION_SETTINGS_FORM,
  editedSettingsErrors,
  type ConnectionSettingsForm,
  type SettingsErrors,
} from '@/components/data-sources/connection-settings'
import { REQUIRED_MESSAGE, focusFirstInvalid } from '@/components/forms/validation'
import { isDataSourceStale } from '@/lib/statusLexicon'

export const EMPTY_DATA_SOURCES: DataSource[] = []

// A source not seen working (successful test or scan) within the shared window
// is no longer a trustworthy "healthy" signal, so we surface staleness instead
// of a confident green status.
export const isHealthCheckStale = isDataSourceStale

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
export interface ConnectionErrors {
  secret: string | null
  settings: SettingsErrors
  /** Required core fields left empty, flagged inline under each. */
  missing: CoreMissing
}

export const NO_CONNECTION_ERRORS: ConnectionErrors = { secret: null, settings: {}, missing: {} }

export interface ConnectionErrorContext {
  mode: 'create' | 'edit'
  baseline: ConnectionSettingsForm
  /** Whether the source being edited stores a password; false on create. */
  passwordSet: boolean
  /** The saved host and port the stored password is sent to; absent on create. */
  stored?: { host: string; port: number }
}

export const CREATE_CONTEXT: ConnectionErrorContext = {
  mode: 'create',
  baseline: EMPTY_CONNECTION_SETTINGS_FORM,
  passwordSet: false,
}

// Some rules read both forms: the Databricks sign-in (a setting) decides
// whether the username is required, and the Trino scheme whether a password
// may be sent at all.
export function connectionErrors(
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

export function hasConnectionErrors(errors: ConnectionErrors): boolean {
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
export function focusFirstInvalidSoon(root: HTMLElement | null) {
  if (!root) return
  requestAnimationFrame(() => focusFirstInvalid(root))
}
