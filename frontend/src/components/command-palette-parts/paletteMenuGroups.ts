import {
  BookOpen,
  Folder,
  GitBranch,
  LayoutDashboard,
  ListChecks,
  LogOut,
  Plus,
  Settings,
  SlidersHorizontal,
  SunMoon,
  Tag,
  UserPlus,
} from 'lucide-react'
import { PROJECT_GROUPS, WORKSPACE_GROUPS, itemVisible } from '@/components/settings/nav'
import { DOCS_SITE_URL } from '@/lib/docsSite'
import {
  buildNavGroups,
  currentOrgSlug,
  navGroupPlace,
  projectHomePath,
  projectPath,
  settingsPath,
  switchProjectPath,
  workspacePath,
} from '@/lib/navigation'
import { isOnboardingDismissed, setOnboardingDismissed } from '@/lib/onboardingDismissal'
import type { EventType, PlanBranchList, Project } from '@/types'
import {
  NAV_KEYWORDS,
  paletteValue,
  SETTINGS_LABEL,
  visibleStaticGroups,
  type PaletteGroup,
  type PaletteIcon,
  type PaletteRow,
} from './paletteSearch'

interface BuildPaletteMenuGroupsInput {
  query: string
  projects: Project[]
  activeProject: Project | null
  eventTypes: EventType[]
  branchList: PlanBranchList['items'] | undefined
  branchId: string | null
  routeSlug: string | undefined
  pathname: string
  isOwner: boolean
  isPlatformAdmin: boolean
  publicDemo: boolean
  canEdit: boolean
  resolvedTheme: string
  goTo: (path: string) => void
  runCommand: (action: () => void) => void
  onSwitchBranch: (targetId: string | null, targetName: string) => void
  onToggleTheme: () => void
  onSignOut: () => void
}

export function buildPaletteMenuGroups({
  query,
  projects,
  activeProject,
  eventTypes,
  branchList,
  branchId,
  routeSlug,
  pathname,
  isOwner,
  isPlatformAdmin,
  publicDemo,
  canEdit,
  resolvedTheme,
  goTo,
  runCommand,
  onSwitchBranch,
  onToggleTheme,
  onSignOut,
}: BuildPaletteMenuGroupsInput): {
  menuGroups: PaletteGroup[]
  accountGroups: PaletteGroup[]
} {
  // A route row's path is its hint, its identity and its action all at once, so
  // it is written once. Every nav row was previously three lines of JSX repeating
  // the same string three times; the array form is what lets `StaticGroup` filter
  // them at all, since a row has to be data before a group can count how many of
  // them are left.
  //
  // No path on screen (#238): every row printed its raw route in
  // mono, which was noise, truncated labels at 390 and showed that Plan pages
  // sit under /settings/. The group heading says where a row lives.
  const navRow = (
    path: string,
    label: string,
    icon: PaletteIcon,
    keywords?: readonly string[],
  ): PaletteRow => ({
    value: paletteValue.nav(path),
    label,
    keywords,
    icon,
    onSelect: () => goTo(path),
  })

  // Workspace destinations: the portfolio, then every settings section the
  // role can open, built from the settings rail's own model so the palette
  // cannot drift from it. It used to list five rows, so "api key", "timezone"
  // or "email" found nothing (#238). Labels are the rail's (each with
  // its own icon, not one sliders icon for all); the words people type for
  // what a section holds are keywords.
  const settingsRows: PaletteRow[] = [...WORKSPACE_GROUPS, ...PROJECT_GROUPS].flatMap(group =>
    group.items
      // The settings rail's own visibility rule: a Platform section is the
      // platform admin's alone, whatever the caller's organization role, and a
      // section a public demo refuses is nobody's there.
      .filter(item => itemVisible(item, isOwner, isPlatformAdmin, publicDemo))
      // Project sections are bound to a project by the address;
      // with none open there is nothing for them to configure.
      .filter(item => !item.path.startsWith('project/') || !!activeProject)
      .map(item => {
        const path = item.path.startsWith('project/') && activeProject
          ? settingsPath(`/settings/${item.path}?project=${encodeURIComponent(activeProject.slug)}`)
          : settingsPath(`/settings/${item.path}`)
        const label = group.label === 'Project'
          ? `Project settings: ${item.label}`
          : (SETTINGS_LABEL[item.id] ?? item.label)
        // The rail's own keywords, and only those: both palettes find a
        // section by the same words ("dark mode", "version").
        return navRow(path, label, item.icon, item.keywords)
      }),
  )
  const navigateRows: PaletteRow[] = [
    navRow(workspacePath(), 'All projects', LayoutDashboard, ['portfolio', 'workspace']),
    // The docs site, in a new tab, from anywhere: Concepts is the in-app
    // glossary, project-scoped, and links nowhere outside the app.
    {
      value: paletteValue.action('open-docs'),
      label: 'Documentation',
      hint: 'Opens in a new tab',
      keywords: ['docs', 'documentation', 'help', 'manual'],
      icon: BookOpen,
      onSelect: () => runCommand(() => window.open(DOCS_SITE_URL, '_blank', 'noopener,noreferrer')),
    },
    ...settingsRows,
  ]

  // Built from the sidebar's own nav model rather than restated here. The
  // hand-written subset this replaces had drifted: 8 destinations (Live
  // activity, Metrics, Anomalies, Plan branches, Reconciliation, Coverage, Audit
  // log, Concepts) had no row at all, so typing "anomalies" matched nothing and
  // fell through to knowledge search, and three surviving rows carried names the
  // sidebar had retired. `ownerOnly` is filtered exactly as
  // app-sidebar.tsx does — offering a non-owner the Audit log row would walk
  // them into the 403 the sidebar is careful not to show them.
  const projectNavGroups: PaletteGroup[] = activeProject
    ? buildNavGroups(activeProject.slug, activeProject.summary).map(group => {
        // Where the sidebar files the rows: "Pages" for its main pages, which
        // sit under no heading there, and "More › Quality" for a group folded
        // under More. Not the bare project name: the Projects group lists
        // that as a row of its own.
        const place = navGroupPlace(group) ?? 'Pages'
        return {
          heading: `${place} — ${activeProject.name}`,
          rows: group.items
            .filter(item => !item.ownerOnly || isOwner)
            .map(item => navRow(item.href, item.label, item.icon, NAV_KEYWORDS[item.id])),
        }
      })
    : []

  // The project destinations that exist outside the nav model: two the sidebar
  // renders inline (Project settings below the groups, Concepts in its footer)
  // and one that is nobody's sidebar entry — the detection settings, which the
  // Anomalies item claims by match. Named as the page names itself; "Monitoring
  // settings" was a third name for it.
  const projectExtraRows: PaletteRow[] = activeProject
    ? [
        navRow(projectPath(currentOrgSlug(), activeProject.slug, '/settings'), 'Project settings', Settings),
        navRow(projectPath(currentOrgSlug(), activeProject.slug, '/concepts'), 'Concepts', BookOpen, ['glossary', 'help']),
        navRow(
          projectPath(currentOrgSlug(), activeProject.slug, '/settings/monitoring'),
          'Detection settings',
          SlidersHorizontal,
          ['sensitivity', 'threshold', 'monitoring'],
        ),
        // The way back to a dismissed getting-started checklist.
        ...(isOnboardingDismissed(activeProject.slug, activeProject.id)
          ? [
              {
                value: paletteValue.nav('onboarding'),
                label: 'Show getting started',
                hint: 'Bring back the setup checklist',
                icon: ListChecks,
                onSelect: () => {
                  setOnboardingDismissed(activeProject.slug, activeProject.id, false)
                  goTo(projectHomePath(activeProject.slug))
                },
              },
            ]
          : []),
      ]
    : []

  // The slug is the hint, so it is already in the haystack `StaticGroup` matches
  // against — which is what keeps a project findable by slug now that cmdk is no
  // longer scoring a stuffed keyword string.
  const projectRows: PaletteRow[] = projects.map(project => ({
    value: paletteValue.project(project.id),
    label: project.name,
    hint: project.slug,
    icon: Folder,
    active: project.slug === routeSlug,
    // The same landing rule as the sidebar's switcher.
    onSelect: () => goTo(switchProjectPath(pathname, routeSlug, project.slug)),
  }))

  // Same arrangement, and the same reason: the raw `name` an engineer would type
  // is the hint, the human `display_name` is the label, and both are matched.
  const eventTypeRows: PaletteRow[] = activeProject
    ? eventTypes.map(eventType => ({
        value: paletteValue.eventType(eventType.id),
        label: eventType.display_name,
        hint: eventType.name,
        icon: Tag,
        iconColor: eventType.color,
        onSelect: () => goTo(projectPath(currentOrgSlug(), activeProject.slug, `/events/${eventType.name}`)),
      }))
    : []

  // One "Switch to …" row per branch the reader is not on: main and every
  // open working branch. Before the switcher has loaded the list there is
  // nothing to name, so one row opens the branches page instead.
  const branchSwitchRows: PaletteRow[] = !activeProject
    ? []
    : branchList
      ? branchList
          .filter(branch =>
            branch.kind === 'main'
              ? branchId !== null && branchId !== branch.id
              : branch.id !== branchId && branch.status !== 'merged' && branch.status !== 'closed',
          )
          .map(branch => ({
            value: paletteValue.branch(branch.id),
            label: `Switch to ${branch.name}`,
            keywords: ['branch', 'switch', 'checkout'],
            icon: GitBranch,
            onSelect: () => onSwitchBranch(branch.kind === 'main' ? null : branch.id, branch.name),
          }))
      : [
          // Its own value: the "Plan branches" jump row already owns
          // nav:<branches path>, and cmdk selects by value, so a shared one
          // would highlight both rows at once.
          {
            ...navRow(projectPath(currentOrgSlug(), activeProject.slug, '/branches'), 'Switch branch…', GitBranch, [
              'branch',
              'checkout',
            ]),
            value: paletteValue.action('switch-branch'),
          },
        ]

  // Commands, not places (#238): a common task can be started from the
  // keyboard. Create actions only where the reader can edit this project; a
  // viewer member would land on a refusal. "New branch" and
  // "Invite member" open their forms (`?new=1`, `?invite=1`), not just the page
  // the form lives on.
  const actionRows: PaletteRow[] = [
    ...(activeProject && canEdit
      ? [
          navRow(projectPath(currentOrgSlug(), activeProject.slug, '/events/all/new'), 'New event', Plus, ['create', 'add']),
          navRow(projectPath(currentOrgSlug(), activeProject.slug, '/metrics/new'), 'New metric', Plus, ['create', 'add']),
          navRow(projectPath(currentOrgSlug(), activeProject.slug, '/branches?new=1'), 'New branch', GitBranch, [
            'create',
            'add',
          ]),
        ]
      : []),
    ...branchSwitchRows,
    ...(isOwner
      ? [navRow(settingsPath('/settings/invitations?invite=1'), 'Invite member', UserPlus, ['add', 'user', 'invite'])]
      : []),
    {
      value: paletteValue.action('toggle-theme'),
      label: resolvedTheme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme',
      keywords: ['theme', 'dark', 'light', 'appearance', 'toggle'],
      icon: SunMoon,
      onSelect: onToggleTheme,
    },
  ]

  const accountRows: PaletteRow[] = [
    {
      value: paletteValue.account('sign-out'),
      label: 'Sign out',
      icon: LogOut,
      onSelect: onSignOut,
    },
  ]

  // Two calls rather than one because the Account group is rendered BELOW the
  // knowledge results while the rest are above them, and the reading order is
  // part of the design.
  const menuGroups = visibleStaticGroups(query, [
    // The current project first, then the workspace (#238): the list
    // used to open on Data sources, Members, Profile and Runtime.
    // The main pages, then More's Plan / Quality / Admin, in the sidebar's
    // order and under the sidebar's headings, so the palette reads as the same
    // map of the product. Never folded: a search has to find every page.
    ...projectNavGroups,
    ...(activeProject
      ? [{ heading: `Settings & help — ${activeProject.name}`, rows: projectExtraRows }]
      : []),
    { heading: 'Actions', rows: actionRows },
    { heading: 'Workspace', rows: navigateRows },
    { heading: 'Projects', rows: projectRows },
    ...(activeProject
      ? [{ heading: `Event types — ${activeProject.name}`, rows: eventTypeRows }]
      : []),
  ])
  const accountGroups = visibleStaticGroups(query, [
    { heading: 'Account', rows: accountRows },
  ])

  return { menuGroups, accountGroups }
}
