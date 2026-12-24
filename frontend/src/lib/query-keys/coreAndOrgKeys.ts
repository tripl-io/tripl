import { queryOptions } from '@tanstack/react-query'
import { projectsApi } from '@/api/projects'
import { projectMembersApi } from '@/api/projectMembers'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { orgRoot } from '@/lib/activeOrg'

/** Workspace data sources — `GET /data-sources`, one list for the whole app. */
export const dataSourcesKey = () => [...orgRoot(), 'dataSources'] as const

/** The releases a project's branches ship in. */
export const releasesKey = (slug: string) => [...orgRoot(), 'releases', slug] as const
/** One release scorecard; under `releasesKey`, so one invalidation refreshes both. */
export const releaseScorecardKey = (slug: string, version: string, branchId: string | undefined) =>
  [...releasesKey(slug), 'scorecard', version, branchId ?? null] as const

/** The project's merge policy — `GET /branch-settings`. */
export const branchSettingsKey = (slug: string) => [...orgRoot(), 'branchSettings', slug] as const

/** Every check-run cache of a project: the history, its filters, the link template. */
export const checkRunsRootKey = (slug: string) => [...orgRoot(), 'checkRuns', slug] as const
/** One page of the check history — `GET /check-runs`. */
export const checkRunsKey = (
  slug: string,
  params: { repository?: string; checkRoot?: string; offset: number },
) => [...checkRunsRootKey(slug), 'list', params] as const
/** The repositories and check directories the history is filtered by. */
export const checkRunDirectoriesKey = (slug: string) =>
  [...checkRunsRootKey(slug), 'directories'] as const
/** The project's link template — `GET /check-run-settings`. */
export const checkRunSettingsKey = (slug: string) =>
  [...checkRunsRootKey(slug), 'settings'] as const
/** "Used in code" on one event — `GET /events/{id}/code-usage`. */
export const eventCodeUsageKey = (slug: string, eventId: string) =>
  [...checkRunsRootKey(slug), 'codeUsage', eventId] as const

/** `GET /tracker-config`, read by the branch tickets panel and TrackerConfigDialog. */
/** Every project's tracker config: what an organization's tracker-default save invalidates. */
export const trackerConfigRootKey = () => [...orgRoot(), 'trackerConfig'] as const
export const trackerConfigKey = (slug: string) => [...trackerConfigRootKey(), slug] as const

/** Project templates — `GET /project-templates`, workspace-wide (F21). */
export const projectTemplatesKey = () => [...orgRoot(), 'projectTemplates'] as const

/** Every project the viewer can see — `GET /projects`, one list for the app. */
export const projectsKey = () => [...orgRoot(), 'projects'] as const

/**
 * The one definition of the projects-list query. Six components read this
 * cache; each used to redeclare it with slightly different options, so
 * whichever mounted first decided how it behaved. Spread it and override only
 * what a reader genuinely needs (`enabled: false` for a cache-only read).
 *
 * Silent for every reader, because its failure has exactly two owners that
 * render it: Layout's "Backend is unavailable" card for every page inside the
 * app shell (the workspace dashboard included — it shows no card of its own),
 * and the settings takeover's card, which mounts outside Layout. Opting out on
 * one observer was not enough — a query's meta is whichever observer set its
 * options last — so the card used to come with a toast saying the same thing.
 * A reader that adds its own error card for this query reports it twice.
 */
export const projectsQueryOptions = () =>
  queryOptions({
    queryKey: projectsKey(),
    queryFn: ({ signal }) => projectsApi.list(signal),
    meta: SILENT_ERROR_META,
  })

// --- Organizations (F20 PR7) ------------------------------------------------

/**
 * The caller's organizations — `GET /orgs`. An ACCOUNT key, like the session:
 * the list is the same whichever organization is active, so it has no
 * organization root.
 */
export const orgsKey = () => ['orgs'] as const
/** Every cached query of one organization: the root its own keys all start with. */
export const orgRootKey = (org: string) => [org] as const
/** One organization, rooted at THAT organization. */
export const orgKey = (org: string) => [org, 'org'] as const
/** One organization's own settings (mail, AI, row limits), rooted at THAT organization. */
export const orgSettingsKey = (org: string) => [org, 'orgSettings'] as const
/** An organization's Jira/Linear defaults (F20 PR12). */
export const orgTrackerDefaultsKey = (org: string) => [org, 'orgTrackerDefaults'] as const
/**
 * Every cached query whose data inherits the platform (operator) settings, in any organization:
 * an organization's settings view (its inherited values and ceilings) and the row caps the scan
 * form quotes. A platform save refreshes them all.
 */
export const inheritsPlatformSettings = (queryKey: readonly unknown[]): boolean =>
  queryKey.includes('orgSettings') || queryKey.includes('rowLimitDefaults')
/**
 * One organization's projects, named explicitly rather than by the active
 * organization: the `/p/{slug}` redirect asks every organization the user
 * belongs to whether it holds the slug. The same key {@link projectsKey}
 * builds while that organization is active, so the two share a cache.
 */
export const orgProjectsKey = (org: string) => [org, 'projects'] as const

/** Every single-project cache, whichever project it holds. */
export const projectRootKey = () => [...orgRoot(), 'project'] as const

/** One project — `GET /projects/{slug}`. */
export const projectKey = (slug: string | undefined) => [...projectRootKey(), slug] as const

/**
 * The one definition of the single-project query; spread it to add `enabled`.
 * With a working branch the summary's plan counters are that branch's,
 * so the branch joins the key; main keeps the bare `projectKey`, which every
 * `projectKey(slug)` invalidation still reaches as a prefix.
 */
export const projectQueryOptions = (slug: string | undefined, branchId?: string | null) =>
  queryOptions({
    queryKey: branchId ? [...projectKey(slug), branchId] : projectKey(slug),
    queryFn: ({ signal }) => projectsApi.get(slug as string, signal, branchId),
  })

// ---------------------------------------------------------------------------
// Session, workspace and instance
// ---------------------------------------------------------------------------

/** Whether the instance still needs its first owner — `GET /auth/status`. */
export const authStatusKey = () => ['auth', 'status'] as const
/** One redemption of an emailed verification token — `POST /auth/verify-email/confirm`.
 * Under `auth` so signing in or out never drops the answer the page is showing. */
export const verifyEmailKey = (token: string) => ['auth', 'verify-email', token] as const

export const usersKey = () => [...orgRoot(), 'users'] as const
/** Who belongs to one project — `GET /projects/{slug}/members`. The reviewer
 * and event-type owner pickers read it too, since only members can be picked. */
export const projectMembersKey = (slug: string | undefined) => [...orgRoot(), 'projectMembers', slug] as const
/** The one definition of the project members query; spread it to add `enabled`. */
export const projectMembersQueryOptions = (slug: string | undefined) =>
  queryOptions({
    queryKey: projectMembersKey(slug),
    queryFn: ({ signal }) => projectMembersApi.list(slug as string, signal),
  })
export const invitationsKey = () => [...orgRoot(), 'invitations'] as const
export const invitationPreviewKey = (token: string | undefined) =>
  [...orgRoot(), 'invitationPreview', token] as const
export const apiKeysKey = () => [...orgRoot(), 'api-keys'] as const
export const serviceSettingsKey = () => [...orgRoot(), 'serviceSettings'] as const
/** The operator's usage-telemetry status (Settings › Platform › Runtime). */
export const telemetryStatusKey = () => [...serviceSettingsKey(), 'telemetry'] as const
/** The built-in AI prompts: fixed per deploy, so outside the settings root. */
export const aiPromptDefaultsKey = () => [...orgRoot(), 'aiPromptDefaults'] as const
/** The instance row caps, readable by any signed-in user (scan form hints). */
export const rowLimitDefaultsKey = () => [...orgRoot(), 'rowLimitDefaults'] as const

/** AI availability. The root is what a settings write invalidates, so every
 * project's copy refreshes. */
export const aiStatusRootKey = () => [...orgRoot(), 'aiStatus'] as const
export const aiStatusKey = (slug: string | null | undefined) => [...aiStatusRootKey(), slug] as const

/** The activity rail: one project's feed, or the workspace feed without one. */
export const activityKey = (slug: string | undefined) =>
  [...orgRoot(), 'activity', slug ?? 'workspace'] as const
/** A shorter page of the same feed (Overview); under the rail's key, so it refreshes with it. */
export const activityPreviewKey = (slug: string | undefined, limit: number) =>
  [...activityKey(slug), 'preview', limit] as const

/** Command palette search; the root is what a reindex invalidates. */
export const commandPaletteSearchRootKey = () => [...orgRoot(), 'commandPaletteSearch'] as const
export const commandPaletteSearchKey = (slug: string | null | undefined, query: string) =>
  [...commandPaletteSearchRootKey(), slug, query] as const
/** The keyword-only answer shown until the full one arrives. */
export const commandPaletteLexicalSearchKey = (slug: string | null | undefined, query: string) =>
  [...commandPaletteSearchKey(slug, query), 'lexical'] as const

export const dataSourceSchemaKey = (dataSourceId: string | null | undefined) =>
  [...orgRoot(), 'data-source-schema', dataSourceId] as const

// `source` is an `AuditSource.key`: one project's history or the organization's.
export const auditKey = (source: string, params: unknown) =>
  [...orgRoot(), 'audit', source, params] as const
export const auditActionsKey = () => [...orgRoot(), 'auditActions'] as const
export const auditEntryKey = (source: string, entryId: string | null) =>
  [...orgRoot(), 'auditEntry', source, entryId] as const

/** Dependency graph (F04, #257). One family, so a plan write can refresh every
 * "Used by" list, confirm-dialog impact and branch Impact panel at once. */
export const dependenciesRootKey = () => [...orgRoot(), 'dependencies'] as const
export const projectDependenciesKey = (slug: string | undefined) =>
  [...dependenciesRootKey(), slug] as const
/** Every dependency cache for one branch (null = main). */
export const branchDependenciesKey = (slug: string | undefined, branchId: string | null | undefined) =>
  [...projectDependenciesKey(slug), branchId] as const
export const entityDependenciesKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  entity: string,
  depth: number,
) => [...branchDependenciesKey(slug, branchId), 'entity', entity, depth] as const
/** The impact of a planned change set; `changes` is its canonical JSON. */
export const impactKey = (
  slug: string | undefined,
  branchId: string | null | undefined,
  changes: string,
) => [...branchDependenciesKey(slug, branchId), 'impact', changes] as const
export const branchImpactKey = (slug: string | undefined, branchId: string) =>
  [...branchDependenciesKey(slug, branchId), 'branchImpact'] as const

/** The reader's own notifications (#259): the list, its unread count and the
 * email prefs share one prefix, so marking read refreshes all of them. */
export const myNotificationsRootKey = () => [...orgRoot(), 'myNotifications'] as const
export const myNotificationsListKey = (unreadOnly: boolean) =>
  [...myNotificationsRootKey(), 'list', unreadOnly] as const
export const myNotificationsUnreadCountKey = () =>
  [...myNotificationsRootKey(), 'unreadCount'] as const
export const myNotificationPrefsKey = () => [...orgRoot(), 'myNotificationPrefs'] as const
/** Every watch state the reader holds in one project. */
export const projectSubscriptionsKey = (slug: string | undefined) => [...orgRoot(), 'subscription', slug] as const
/** The reader's watch state on one entity — `GET /projects/{slug}/subscriptions/{type}/{id}`. */
export const subscriptionKey = (slug: string | undefined, entityType: string, entityId: string | undefined) =>
  [...projectSubscriptionsKey(slug), entityType, entityId] as const
