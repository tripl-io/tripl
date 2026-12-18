import {
  Activity,
  Building2,
  Archive,
  Cpu,
  Database,
  Key,
  ListChecks,
  Ticket,
  Lock,
  Mail,
  Search,
  Server,
  Shield,
  SlidersHorizontal,
  Sparkles,
  User,
  UserCog,
  UserPlus,
  Users,
  type LucideIcon,
} from 'lucide-react'
import {
  enterpriseTeasers,
  extensionSettingsSections,
  type ExtensionSettingsSection,
} from '@/extensions'
import { stripOrgPrefix } from '@/lib/activeOrg'
import { PLATFORM_SECTION_LABELS, platformSectionPath } from './platform-sections'

/**
 * Navigation model for the full-takeover Settings area. Two top-level contexts
 * (Project / Organization). Everything functional lives in the app sidebar now;
 * this holds only genuine configuration. Recreated from the design mockup
 * (design/tripl/project/settings-kit.jsx — SETTINGS_NAV).
 */

export type SettingsContext = 'project' | 'workspace'

export type SettingsNavItem = {
  id: string
  label: string
  icon: LucideIcon
  /** Route segment under /settings (e.g. 'project/general'). */
  path: string
  /**
   * Owner-only sections are hidden for everyone but an owner or admin of the
   * organization (`isOwner`).
   */
  ownerOnly?: boolean
  /**
   * An operator's section (the Platform group, the platform console): shown
   * only to a platform admin, whatever their organization role. Wins over
   * `ownerOnly`.
   */
  platformOnly?: boolean
  /**
   * What people type when they look for this section but do not know its name
   * ("timezone" finds General). Palettes match on these as well as the label
   * (#238). Only words the label and the other keywords do not already
   * contain: the palettes match substrings of all of them, and this list
   * ships in the entry chunk.
   */
  keywords?: readonly string[]
  /**
   * A short tag after the label for a section that is not built yet ("Soon").
   * Rail only; the section keeps its plain label everywhere else (#238,
   * #243).
   */
  tag?: string
  /**
   * A section built around a wide table (data sources, the audit
   * log, the platform console): its content column widens to the room there
   * is instead of the narrow form width every other section shares, so
   * columns are not cut off behind a horizontal scroll on a wide screen.
   */
  wide?: boolean
  /**
   * A section a public demo refuses: the server answers every change on it
   * with `403` there, because the change would reach outside the instance
   * (mail, AI, trackers, sign-in) or set what the demo keeps fixed (limits).
   * On a public demo the rail and both palettes leave it out, as the app leaves
   * out the demo's other refused actions, and its address says the demo does
   * not offer it. An extension sets it on the page of a router it marks
   * `outbound`.
   */
  refusedOnPublicDemo?: boolean
}

export type SettingsNavGroup = {
  label: string
  sub: string
  /** One-line descriptor framing the group's scope (rendered under the label). */
  desc: string
  items: SettingsNavItem[]
}

export const PROJECT_GROUPS: SettingsNavGroup[] = [
  {
    label: 'Project',
    sub: 'Project',
    desc: "Configuration for this project's tracking plan",
    items: [
      {
        id: 'general',
        label: 'General',
        icon: SlidersHorizontal,
        path: 'project/general',
        keywords: ['project name', 'timezone', 'slug', 'rename', 'description', 'app version', 'delete project'],
      },
      // "Access", not "Members": the Workspace group has its own Members (the
      // instance roster), and two items with one label read as the same page
      // in the rail and in both palettes.
      {
        id: 'project-members',
        label: 'Access',
        icon: UserCog,
        path: 'project/members',
        keywords: ['members', 'people', 'team', 'roles', 'add member', 'permissions', 'who can see'],
      },
      {
        id: 'plan-rules',
        label: 'Plan rules',
        icon: Shield,
        path: 'project/plan-rules',
        // Last in the group: the page lists the gates a plan change passes in
        // this project, and where the organization's own rules are set.
        keywords: ['naming rules', 'conventions', 'policy', 'merge policy', 'governance'],
      },
      // The runs `tripl check --upload` recorded, and the link template that
      // turns "used in code" on an event into links to the repository.
      {
        id: 'check-runs',
        label: 'Check runs',
        icon: ListChecks,
        path: 'project/check-runs',
        keywords: ['tripl check', 'ci', 'upload', 'used in code', 'repository', 'link template', 'pipeline', 'commit'],
      },
    ],
  },
]

const CORE_WORKSPACE_GROUPS: SettingsNavGroup[] = [
  {
    // "Organization", not "Workspace" (F20 PR7): everything here belongs to
    // the organization the app acts in, and differs from one to the next.
    label: 'Organization',
    sub: 'Organization',
    desc: 'Shared across everyone in the organization',
    items: [
      // The organization's General page, labelled "Details" in the rail: the
      // Project group already has a "General", and two items with one label
      // read as the same page in the rail and in both palettes.
      {
        id: 'org-general',
        label: 'Details',
        icon: Building2,
        path: 'organization/general',
        keywords: ['general', 'organization', 'name', 'rename', 'slug', 'delete organization', 'create organization'],
      },
      {
        id: 'members',
        label: 'Members',
        icon: Users,
        path: 'members',
        keywords: ['users', 'people', 'roles', 'team', 'invite', 'remove member', 'transfer ownership'],
      },
      // Named sets of members (F20): a Docs note can be shared with one, and
      // Enterprise escalation policies name them too. Everyone reads them;
      // owners and admins manage them.
      {
        id: 'groups',
        label: 'Groups',
        icon: Users,
        path: 'organization/groups',
      },
      {
        id: 'invitations',
        label: 'Invitations',
        icon: UserPlus,
        path: 'invitations',
        ownerOnly: true,
        keywords: ['invite', 'add member', 'revoke'],
      },
      {
        id: 'sources',
        label: 'Data sources',
        icon: Database,
        path: 'data-sources',
        wide: true,
        keywords: ['warehouse', 'database', 'connection', 'clickhouse', 'postgres', 'bigquery', 'databricks', 'snowflake', 'greenplum', 'redshift', 'trino', 'starburst', 'athena', 'credentials'],
      },
      {
        id: 'apikeys',
        label: 'API keys',
        icon: Key,
        path: 'api-keys',
        keywords: ['token', 'api key', 'integration'],
      },
      // The organization's own settings (F20 PR9-PR12): its mail relay, AI
      // provider, search embeddings, photo storage and row caps, each inheriting the
      // platform's value until it sets one; and the tracker defaults its
      // projects fall back to. A public demo refuses every change to them
      // ("change organization settings").
      {
        id: 'org-email',
        label: 'Email',
        icon: Mail,
        path: 'organization/email',
        ownerOnly: true,
        refusedOnPublicDemo: true,
      },
      {
        id: 'org-ai',
        label: 'AI',
        icon: Sparkles,
        path: 'organization/ai',
        ownerOnly: true,
        refusedOnPublicDemo: true,
      },
      {
        // "Semantic search", not "Search": the page sets the embeddings the
        // organization's search runs on, and the same group lists the
        // Enterprise "Search projects", which is a search tool, not a setting.
        id: 'org-search',
        label: 'Semantic search',
        icon: Search,
        path: 'organization/search',
        ownerOnly: true,
        refusedOnPublicDemo: true,
        keywords: ['embeddings', 'vector'],
      },
      {
        // "Photos", not "Storage": the Platform group's "Storage" is the
        // operator's store, and two items with one label read as one page.
        id: 'org-storage',
        label: 'Photos',
        icon: Archive,
        path: 'organization/storage',
        ownerOnly: true,
        refusedOnPublicDemo: true,
      },
      {
        id: 'org-trackers',
        label: 'Trackers',
        icon: Ticket,
        path: 'organization/trackers',
        ownerOnly: true,
        refusedOnPublicDemo: true,
        keywords: ['jira', 'linear', 'tickets'],
      },
      {
        id: 'org-limits',
        label: 'Limits',
        icon: SlidersHorizontal,
        path: 'organization/limits',
        ownerOnly: true,
        refusedOnPublicDemo: true,
      },
    ],
  },
  {
    label: 'Account',
    sub: 'You',
    desc: 'Settings just for you',
    items: [
      {
        id: 'profile',
        label: 'Profile',
        icon: User,
        path: 'profile',
        keywords: ['name', 'email', 'avatar', 'account', 'appearance', 'theme', 'dark mode'],
      },
      // "Password & sessions", not "Security": the Platform group has its own
      // "Security & access", and two items called Security one group apart
      // read as the same page (#238).
      {
        id: 'security',
        label: 'Password & sessions',
        icon: Lock,
        path: 'security',
        keywords: ['security', 'sign in', 'sign out'],
      },
    ],
  },
  {
    // The operator console (F20 PR9): tripl's own infrastructure, and the mail
    // relay and AI provider every organization without its own inherits.
    // Platform admins only, whatever their organization role.
    label: 'Platform',
    sub: 'Platform admin',
    desc: 'Server-wide settings',
    // Labels and paths from platform-sections.ts, which imports nothing, so
    // the Platform pages can take their names from the same copy.
    items: [
      // The console (every organization and account on the instance) is the
      // Enterprise edition's: its items come before Runtime (extensions/teasers.ts).
      {
        id: 'runtime',
        label: PLATFORM_SECTION_LABELS.runtime,
        icon: Cpu,
        path: platformSectionPath('runtime'),
        platformOnly: true,
        keywords: ['base url', 'row limit', 'telemetry'],
      },
      {
        id: 'email',
        label: PLATFORM_SECTION_LABELS.email,
        icon: Mail,
        path: platformSectionPath('email'),
        platformOnly: true,
        keywords: ['smtp', 'email'],
      },
      {
        id: 'ai',
        label: PLATFORM_SECTION_LABELS.ai,
        icon: Sparkles,
        path: platformSectionPath('ai'),
        platformOnly: true,
        keywords: ['llm', 'openai', 'model', 'embeddings'],
      },
      {
        id: 'inst-security',
        label: PLATFORM_SECTION_LABELS.security,
        icon: Shield,
        path: platformSectionPath('security'),
        platformOnly: true,
        keywords: ['registration', 'sign up', 'sessions', 'cors', 'rate limit'],
      },
      {
        // Event photos are all this page stores, and nothing on it expires:
        // no "retention" here.
        id: 'storage',
        label: PLATFORM_SECTION_LABELS.storage,
        icon: Archive,
        path: platformSectionPath('storage'),
        platformOnly: true,
        keywords: ['photos', 'files', 'gcs', 'bucket'],
      },
      {
        id: 'observability',
        label: PLATFORM_SECTION_LABELS.observability,
        icon: Activity,
        path: platformSectionPath('observability'),
        platformOnly: true,
        keywords: ['logs', 'metrics', 'prometheus', 'tracing', 'opentelemetry'],
      },
      {
        id: 'system',
        label: PLATFORM_SECTION_LABELS.system,
        icon: Server,
        path: platformSectionPath('system'),
        platformOnly: true,
        keywords: ['version', 'health', 'migration', 'celery', 'redis'],
      },
    ],
  },
]

/**
 * `groups` with the extensions' settings items placed: each before or after the
 * item it names (in its group), or at the end of its group. New arrays; `groups` is
 * left as it is.
 */
export function withExtensionItems(
  groups: readonly SettingsNavGroup[],
  sections: readonly Pick<ExtensionSettingsSection, 'group' | 'after' | 'before' | 'item'>[],
): SettingsNavGroup[] {
  return groups.map((group) => {
    let items = [...group.items]
    for (const section of sections) {
      if (section.group !== group.label) continue
      const before = section.before ? items.findIndex((item) => item.id === section.before) : -1
      if (before >= 0) {
        items = [...items.slice(0, before), section.item, ...items.slice(before)]
        continue
      }
      const at = section.after ? items.findIndex((item) => item.id === section.after) : -1
      items = at < 0 ? [...items, section.item] : [...items.slice(0, at + 1), section.item, ...items.slice(at + 1)]
    }
    return { ...group, items }
  })
}

// Extension sections, then the Enterprise features this build does not have
// (tagged "Enterprise", where the real item would be).
export const WORKSPACE_GROUPS: SettingsNavGroup[] = withExtensionItems(CORE_WORKSPACE_GROUPS, [
  ...extensionSettingsSections,
  ...enterpriseTeasers,
])

export const SETTINGS_NAV: Record<SettingsContext, SettingsNavGroup[]> = {
  project: PROJECT_GROUPS,
  workspace: WORKSPACE_GROUPS,
}

/**
 * `/settings/<x>` addresses from before the takeover, each the section path it
 * now redirects to: the instance sections that moved under `instance/`, two
 * renamed ones, and sections that moved family (the organization audit log,
 * once under `instance/`). App.tsx routes them from this map, and the browser tab names
 * the redirect's one frame after where it lands rather than "Page not found".
 */
export const LEGACY_SETTINGS_REDIRECTS: Readonly<Record<string, string>> = {
  runtime: 'instance/runtime',
  ai: 'instance/ai',
  email: 'instance/email',
  storage: 'instance/storage',
  observability: 'instance/observability',
  system: 'instance/system',
  users: 'members',
  account: 'profile',
  'instance/audit': 'organization/audit',
}

/**
 * The section families routed as `/settings/<family>/:sub`: the area answers
 * any section there, redirecting one it does not have to a page of the family.
 * The project family is not one — its sections are routed one by one, and any
 * other `project/<x>` is a 404.
 */
export const SETTINGS_SUB_ROUTED_FAMILIES = ['organization', 'instance', 'platform'] as const

export const SETTINGS_STORAGE_KEY = 'tripl.settings'

/**
 * The settings section a URL points at, or `null` when it points outside the
 * takeover altogether.
 *
 * `null` is the answer the unsaved-work predicate treats as "leaving the area",
 * which no draft survives. A bare `/settings` counts as leaving too: it is not a
 * section, and nothing renders a draft there.
 *
 * Exists so the navigation blocker can ask about a DESTINATION the same question
 * the rail asks about a link — one parser, so a Back press and a click cannot
 * disagree about where they are going.
 */
export function sectionPathForUrl(pathname: string): string | null {
  const prefix = '/settings/'
  if (!pathname.startsWith(prefix)) return null
  return pathname.slice(prefix.length).replace(/\/+$/, '') || null
}

/**
 * The rail label of a section path ('project/general' -> 'General'), or
 * `undefined` for a path the rail does not list. Lets the area name the page
 * before its lazy chunk arrives (#237) and above the owner-only and
 * pick-a-project states.
 */
export function sectionLabel(path: string): string | undefined {
  // Not a rail item (the switcher links to it), but a page with a title.
  if (path === 'organization/new') return 'New organization'
  return itemForPath(path)?.label
}

/** Whether the section at `path` takes the wide content column (`wide`). */
export function sectionIsWide(path: string): boolean {
  return itemForPath(path)?.wide === true
}

/** Whether a public demo refuses the section at `path` (`refusedOnPublicDemo`). */
export function sectionRefusedOnPublicDemo(path: string): boolean {
  return itemForPath(path)?.refusedOnPublicDemo === true
}

/** The rail item at a section path, in either context. */
function itemForPath(path: string): SettingsNavItem | undefined {
  for (const groups of Object.values(SETTINGS_NAV)) {
    for (const group of groups) {
      const item = group.items.find((candidate) => candidate.path === path)
      if (item) return item
    }
  }
  return undefined
}

/**
 * The words on the way out of the takeover. The label names where the link
 * really goes: with no project bound `backHref` is the workspace list, and a
 * link promising "project" that lands there was a mismatch.
 */
export function backToLabel(backHref: string, projectName?: string): string {
  if (stripOrgPrefix(backHref) === '/workspace') return 'Back to workspace'
  return projectName ? `Back to ${projectName}` : 'Back to project'
}

/** Resolve which context owns a given section path. Defaults to 'workspace'. */
export function contextForPath(path: string): SettingsContext {
  return path.startsWith('project/') ? 'project' : 'workspace'
}

/**
 * Whether a section is shown to this caller (F20 PR4).
 *
 * `isOwner` is an owner or admin of the organization; `isPlatformAdmin` the
 * operator flag. A platform-only section needs the flag; an owner-only one
 * takes the org role. On a public demo (`publicDemo`) a section the demo
 * refuses is nobody's.
 */
export function itemVisible(
  item: Pick<SettingsNavItem, 'ownerOnly' | 'platformOnly' | 'refusedOnPublicDemo'>,
  isOwner: boolean,
  isPlatformAdmin = false,
  publicDemo = false,
): boolean {
  if (publicDemo && item.refusedOnPublicDemo) return false
  if (item.platformOnly) return isPlatformAdmin
  return !item.ownerOnly || isOwner
}

/** The groups of a context with the sections this caller may open; a group left empty is dropped. */
export function visibleGroups(
  ctx: SettingsContext,
  isOwner: boolean,
  isPlatformAdmin = false,
  publicDemo = false,
): SettingsNavGroup[] {
  return SETTINGS_NAV[ctx]
    .map((group) => ({
      ...group,
      items: group.items.filter((item) => itemVisible(item, isOwner, isPlatformAdmin, publicDemo)),
    }))
    .filter((group) => group.items.length > 0)
}

/**
 * Every settings group (project + workspace) in one flat, owner-filtered list.
 * The settings nav no longer splits project vs workspace behind a segmented
 * toggle — all config lives under a single scrollable rail.
 */
export function visibleGroupsAll(
  isOwner: boolean,
  isPlatformAdmin = false,
  publicDemo = false,
): SettingsNavGroup[] {
  return [
    ...visibleGroups('project', isOwner, isPlatformAdmin, publicDemo),
    ...visibleGroups('workspace', isOwner, isPlatformAdmin, publicDemo),
  ]
}
