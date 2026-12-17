/** Where the organization's settings page lives. */
export const ORG_SETTINGS_PATH = '/settings/organization/general'

/** The "Create organization" page, its own entry apart from Details. */
export const NEW_ORG_PATH = '/settings/organization/new'

/**
 * Whether the organization switcher is drawn: only for someone in more than
 * one organization. With one there is nothing to switch to, and a control
 * that names the only organization on every page is noise (owner decision 2).
 */
export function shouldShowOrgSwitcher(orgCount: number): boolean {
  return orgCount > 1
}
