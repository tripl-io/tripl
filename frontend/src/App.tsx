import { Suspense, useState, type ReactNode } from 'react'
import { Link, Navigate, Route, Routes, useLocation, useParams, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ActiveOrgProvider } from './components/active-org-provider'
import { LegacyProjectRoute } from './components/legacy-project-route'
import { AuthProvider } from './components/auth-provider'
import { useAuth } from './components/auth-context'
import { EmailVerificationGate } from './components/email-verification-gate'
import { ErrorState } from './components/error-state'
import { RouteErrorBoundary } from './components/error-boundary'
import { KeyedRoute } from './components/keyed-route'
import Layout from './components/Layout'
import { ThemeProvider } from './components/theme-provider'
import { Button } from './components/ui/button'
import { Toaster } from './components/ui/sonner'
import { PageSkeleton, ShellSkeleton, type PageSkeletonVariant } from './components/states/skeletons'
import { GateCard, ShellStandIn } from './components/states/shell-stand-in'
import {
  LEGACY_SETTINGS_REDIRECTS,
  SETTINGS_STORAGE_KEY,
  SETTINGS_SUB_ROUTED_FAMILIES,
} from './components/settings/nav'
import { useDocumentTitle } from './hooks/useDocumentTitle'
import { DocumentEntityTitleContext } from './components/shell-chrome-context'
import { postLoginDestination } from './lib/authRedirect'
import { lazyWithReload } from './lib/lazyWithReload'
import { currentOrgSlug, projectHomePath, projectPath, settingsPath, workspacePath } from './lib/navigation'
import { projectsQueryOptions } from './lib/queryKeys'
import { useIsOwner } from './lib/permissions'
import { NotFoundState } from './components/not-found-state'
// Static on purpose: the page is a few hundred bytes and the shell already
// renders its NotFoundState, so a lazy split bought nothing but a warning.
import NotFoundPage from './pages/NotFoundPage'
import { extensionRoutes } from './extensions'

const AuthPage = lazyWithReload(() => import('./pages/AuthPage'))
const InvitePage = lazyWithReload(() => import('./pages/InvitePage'))
const VerifyEmailPage = lazyWithReload(() => import('./pages/VerifyEmailPage'))
const MainPage = lazyWithReload(() => import('./pages/ProjectsPage'))
const EventsPage = lazyWithReload(() => import('./pages/EventsPage'))
const EventEditPage = lazyWithReload(() => import('./pages/events/EventForm'))
const EventBulkPage = lazyWithReload(() => import('./pages/events/EventBulkForm'))
const OverviewPage = lazyWithReload(() => import('./pages/OverviewPage'))
const MonitorDetailPage = lazyWithReload(() => import('./pages/MonitorDetailPage'))
const MonitoringDetailPage = lazyWithReload(() => import('./pages/MonitoringDetailPage'))
const ProjectSettingsPage = lazyWithReload(() => import('./pages/ProjectSettingsPage'))
const ProjectScansPage = lazyWithReload(() => import('./pages/ProjectScansPage'))
const ReconciliationPage = lazyWithReload(() => import('./pages/ReconciliationPage'))
const DuplicatesPage = lazyWithReload(() => import('./pages/DuplicatesPage'))
const AnnotationsPage = lazyWithReload(() => import('./pages/AnnotationsPage'))
const AnomaliesPage = lazyWithReload(() => import('./pages/AnomaliesPage'))
const MetricsPage = lazyWithReload(() => import('./pages/metrics/MetricsPage'))
const MetricEditPage = lazyWithReload(() => import('./pages/metrics/MetricForm'))
const FactTableEditPage = lazyWithReload(() => import('./pages/fact-tables/FactTableForm'))
const CoveragePage = lazyWithReload(() => import('./pages/CoveragePage'))
const ConceptsPage = lazyWithReload(() => import('./pages/ConceptsPage'))
const SettingsArea = lazyWithReload(() => import('./pages/settings-area/SettingsArea'))
const DocsPage = lazyWithReload(() => import('./pages/docs/DocsPage'))

/**
 * Route-level loading: a page-shaped skeleton rather than "Loading page…" in
 * an empty column (#237 group). The variant follows the page's shape,
 * so the header, stat strip and first card are where the page will draw them.
 */
function RouteFallback({ variant = 'list', label = 'Loading page…' }: {
  variant?: PageSkeletonVariant
  label?: string
}) {
  return <PageSkeleton variant={variant} label={label} />
}

/**
 * Suspense for one lazy page, keyed by the PAGE it renders.
 *
 * One policy for every route. An unkeyed boundary is reused across
 * navigations, and because router navigations run in a transition React keeps
 * the previous, already-resolved page on screen while the next chunk downloads
 * — with nothing saying anything is happening, so on a slow network a nav
 * click reads as ignored and gets clicked again. A boundary keyed by page
 * mounts fresh when the page changes and shows its fallback at once.
 *
 * The key names the page, not the route pattern: the events list and an
 * event's detail are two patterns serving ONE EventsPage, and a per-pattern key
 * would remount it (losing filters and scroll) on every row click. Metric
 * routes keep one key per form or tab, as before.
 */
function withSuspense(
  pageKey: string,
  element: ReactNode,
  variant: PageSkeletonVariant = 'list',
  label = 'Loading page…',
) {
  return (
    <Suspense key={pageKey} fallback={<RouteFallback variant={variant} label={label} />}>
      {element}
    </Suspense>
  )
}

function withMetricSuspense(routeKey: string, element: ReactNode, variant: PageSkeletonVariant = 'list') {
  return withSuspense(routeKey, element, variant, 'Loading metrics…')
}

/**
 * The session check. Kept as a quiet centred line rather than a shell
 * skeleton: it resolves to either the app or the sign-in card, and a skeleton
 * of the app would flash under /auth.
 */
function FullScreenFallback({ label }: { label: string }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex min-h-screen items-center justify-center bg-background px-6 text-body text-fg-tertiary"
    >
      {label}
    </div>
  )
}

/**
 * Suspense for a page that renders OUTSIDE the app shell — sign-in, an
 * invitation, the emailed verification link, an extension's public page.
 * The in-shell page skeleton has no shell around it there: it drew a bare,
 * unbranded admin form against the top-left corner before the page's own
 * centred card, the first thing a new visitor saw. These wait on the same
 * quiet centred line as the session check instead.
 */
function withStandaloneSuspense(pageKey: string, element: ReactNode) {
  return (
    <Suspense key={pageKey} fallback={<FullScreenFallback label="Loading…" />}>
      {element}
    </Suspense>
  )
}

function SessionFallback() {
  return <FullScreenFallback label="Checking session…" />
}

function SessionError() {
  const auth = useAuth()

  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-6">
      <div className="w-full max-w-lg">
        <ErrorState
          title="Authentication unavailable"
          description="The frontend could not verify the current session."
          error={auth.error}
          onRetry={auth.refresh}
          retryLabel="Retry session check"
        />
      </div>
    </div>
  )
}

function RequireAuth({ children }: { children: ReactNode }) {
  const auth = useAuth()
  const location = useLocation()

  if (auth.status === 'loading') {
    return <SessionFallback />
  }
  if (auth.status === 'error') {
    return <SessionError />
  }
  if (auth.status === 'anonymous') {
    return <Navigate to="/auth" replace state={{ from: location }} />
  }
  // Hosted mode: an unverified account sees "Check your inbox", not the app.
  return <EmailVerificationGate>{children}</EmailVerificationGate>
}

/**
 * A signed-in visitor on a link meant for someone without a session — a
 * password reset. Bouncing them to `/` dropped the token and read
 * as a broken link; this says who they are signed in as and lets
 * them sign out without leaving the URL.
 */
function SignedInInterstitial({ purpose }: { purpose: string }) {
  const auth = useAuth()
  const who = auth.user?.email ?? auth.user?.name ?? 'another account'
  return (
    <ShellStandIn>
      <GateCard
        title="You are already signed in"
        body={<>You are signed in as <strong>{who}</strong>. Sign out to {purpose}.</>}
      >
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            onClick={() => void auth.logout()}
            disabled={auth.isLoggingOut}
          >
            {auth.isLoggingOut ? 'Signing out…' : 'Sign out and continue'}
          </Button>
          <Button asChild variant="outline">
            <Link to="/">Back to the app</Link>
          </Button>
        </div>
      </GateCard>
    </ShellStandIn>
  )
}

function AnonymousOnly({
  children,
  signedInPurpose,
}: {
  children: ReactNode
  /** Set for links that must not silently redirect a signed-in visitor. */
  signedInPurpose?: string
}) {
  const auth = useAuth()
  const location = useLocation()
  // Only someone who ARRIVED signed in gets the interstitial. Signing in on the
  // page itself — accepting the invitation, or logging in after a reset — is
  // the page doing its job, and goes on to the destination as before.
  const [arrivedSignedIn, setArrivedSignedIn] = useState<boolean | null>(null)
  if (auth.status === 'anonymous' && arrivedSignedIn !== false) setArrivedSignedIn(false)
  if (auth.status === 'authenticated' && arrivedSignedIn === null) setArrivedSignedIn(true)

  if (auth.status === 'loading') {
    return <SessionFallback />
  }
  if (auth.status === 'error') {
    return <SessionError />
  }
  if (auth.status === 'authenticated') {
    if (signedInPurpose && arrivedSignedIn !== false) {
      return <SignedInInterstitial purpose={signedInPurpose} />
    }
    return <Navigate to={postLoginDestination(location.state)} replace />
  }
  return <>{children}</>
}

/**
 * /invite/:token. Signed out, the page redeems the invitation into a new
 * account. Someone who ARRIVED signed in may accept it into that account
 * (`POST /auth/invitations/{token}/accept` without a password, F20 PR6) or
 * sign out to use another one; the API's refusal — a different address, an
 * unverified one in hosted mode — is shown as it says it. Signing in on the
 * page itself (the new-account path) goes on into the app, as before.
 */
function InviteRoute() {
  const auth = useAuth()
  const location = useLocation()
  const [arrivedSignedIn, setArrivedSignedIn] = useState<boolean | null>(null)
  if (auth.status === 'anonymous' && arrivedSignedIn !== false) setArrivedSignedIn(false)
  if (auth.status === 'authenticated' && arrivedSignedIn === null) setArrivedSignedIn(true)

  if (auth.status === 'loading') {
    return <SessionFallback />
  }
  if (auth.status === 'error') {
    return <SessionError />
  }
  if (auth.status === 'authenticated' && arrivedSignedIn === false) {
    return <Navigate to={postLoginDestination(location.state)} replace />
  }
  const signedIn = auth.status === 'authenticated' && auth.user
    ? {
        email: auth.user.email,
        isSigningOut: auth.isLoggingOut,
        signOut: () => void auth.logout(),
      }
    : undefined
  return withStandaloneSuspense('invite', <InvitePage signedIn={signedIn} />)
}

/** /auth — a password-reset link keeps its token when someone is signed in. */
function AuthRoute() {
  const [searchParams] = useSearchParams()
  const resetting = searchParams.has('reset_token')
  return (
    <AnonymousOnly signedInPurpose={resetting ? 'reset the password' : undefined}>
      {withStandaloneSuspense('auth', <AuthPage />)}
    </AnonymousOnly>
  )
}

/** A pre-takeover settings address, sent to its section with the query string and hash kept. */
function LegacySettingsRedirect({ section }: { section: string }) {
  const { search, hash } = useLocation()
  return <Navigate to={`/settings/${section}${search}${hash}`} replace />
}

function ProjectSettingsRedirect({ tab }: { tab: string }) {
  const { slug } = useParams<{ slug: string }>()
  return <Navigate to={projectPath(currentOrgSlug(), slug, `/settings/${tab}`)} replace />
}

function DataSourceRedirect() {
  const { dsId } = useParams<{ dsId: string }>()
  return <Navigate to={`/settings/data-sources/${dsId}`} replace />
}

/**
 * Legacy `/p/:slug/events/detail/:eventId` → canonical event monitoring detail.
 * The legacy URL mounted MonitoringDetailPage with no `:scope` segment, which
 * crashed scope resolution; redirecting keeps every entry point on the
 * canonical `/monitoring/event/:id` route.
 */
function EventDetailRedirect() {
  const { slug, eventId } = useParams<{ slug: string; eventId: string }>()
  return <Navigate to={projectPath(currentOrgSlug(), slug, `/monitoring/event/${eventId}`)} replace />
}

/**
 * `/p/:slug/monitors` → the Monitors section of Alerting.
 *
 * The standalone page rendered the same AlertRule rows the Alerting page
 * already owned, so it was merged in. The path stays reachable
 * because it is in bookmarks and in the "Mute or tune a rule" links written
 * before the merge. The per-rule detail at `/monitors/:monitorId` is NOT
 * redirected — it is the rule's fired history, which no section carries.
 */
function MonitorsRedirect() {
  const { slug } = useParams<{ slug: string }>()
  return <Navigate to={projectPath(currentOrgSlug(), slug, '/alerting?section=monitors')} replace />
}

/**
 * Legacy fact-tables routes → the Fact tables tab under Metrics. Fact tables are
 * no longer a standalone top-level surface; these redirects keep existing links
 * and bookmarks working while preserving the `:slug` / `:factTableId` params.
 */
function FactTablesRedirect() {
  const { slug } = useParams<{ slug: string }>()
  return <Navigate to={projectPath(currentOrgSlug(), slug, '/metrics/fact-tables')} replace />
}

/**
 * Legacy `/p/:slug/settings/scans[/:itemId]` → the top-level Scans surface.
 * Scans are an operational surface, not a settings tab. This redirect is
 * permanent: bookmarks, the activity feed's own deep links, and every doc
 * written before the move go through it.
 */
function ScansRedirect() {
  const { slug, itemId } = useParams<{ slug: string; itemId?: string }>()
  return <Navigate to={itemId ? projectPath(currentOrgSlug(), slug, `/scans/${itemId}`) : projectPath(currentOrgSlug(), slug, '/scans')} replace />
}

/**
 * Bare `/p/:slug` → the project's home. It used to render the Events list, so
 * a project link from outside the app opened on a different page than every
 * in-app project entry (#250).
 */
function ProjectHomeRedirect() {
  const { slug } = useParams<{ slug: string }>()
  return <Navigate to={projectHomePath(slug ?? '')} replace />
}

function FactTablesNewRedirect() {
  const { slug } = useParams<{ slug: string }>()
  return <Navigate to={projectPath(currentOrgSlug(), slug, '/metrics/fact-tables/new')} replace />
}

function FactTableEditRedirect() {
  const { slug, factTableId } = useParams<{ slug: string; factTableId: string }>()
  return <Navigate to={projectPath(currentOrgSlug(), slug, `/metrics/fact-tables/${factTableId}/edit`)} replace />
}

/**
 * `/o/:org/settings/<section>`: the settings takeover for that organization,
 * which lives at `/settings/<section>?org=<org>`. An organization the user is
 * not in is a 404 — never a quiet hop into the settings of another one.
 */
function OrgSettingsRedirect() {
  const auth = useAuth()
  const location = useLocation()
  const { org = '', '*': rest = '' } = useParams<{ org: string; '*': string }>()
  if (!auth.user?.orgs?.some((membership) => membership.slug === org)) {
    return (
      <NotFoundState
        title="Organization not found"
        description="This organization does not exist, or you are not a member of it."
        homeHref="/"
      />
    )
  }
  return <Navigate to={`${settingsPath(`/settings/${rest}${location.search}`, org)}${location.hash}`} replace />
}

/**
 * Every page of a project, relative to its address. Mounted twice (F20 PR7):
 * under `/o/:org/p/:slug`, the address of a project inside its organization,
 * and under the legacy `/p/:slug`, which {@link LegacyProjectRoute} moves to the
 * former and otherwise renders as before.
 */
function projectRoutes() {
  return (
    <>
      <Route path="monitoring" element={<ProjectSettingsRedirect tab="monitoring" />} />
      <Route path="events/detail/:eventId" element={<EventDetailRedirect />} />
      {/* Keyed per entity: the page is reached from itself (successor links, the
          bell, Back), and a reused instance kept the previous entity's chart,
          filters and tab under the new header. */}
      <Route
        path="monitoring/:scope/:id"
        element={withSuspense(
          'monitoring-detail',
          <KeyedRoute params={['slug', 'scope', 'id']}><MonitoringDetailPage /></KeyedRoute>,
          'detail',
        )}
      />
      <Route path="events/:tab/new" element={withSuspense('event-edit', <EventEditPage />, 'form')} />
      {/* Before /events/:tab/:eventId, or "bulk" resolves as an event id. */}
      <Route path="events/:tab/bulk" element={withSuspense('event-bulk', <EventBulkPage />, 'form')} />
      <Route path="events/:tab/:eventId/edit" element={withSuspense('event-edit', <EventEditPage />, 'form')} />
      <Route path="events/:tab/:eventId" element={withSuspense('events', <EventsPage />)} />
      <Route path="events/:tab" element={withSuspense('events', <EventsPage />)} />
      <Route path="events" element={withSuspense('events', <EventsPage />)} />
      <Route path="overview" element={withSuspense('overview', <OverviewPage />, 'dashboard')} />
      <Route path="monitors" element={<MonitorsRedirect />} />
      <Route path="monitors/:monitorId" element={withSuspense('monitor-detail', <MonitorDetailPage />, 'detail')} />
      <Route path="reconciliation" element={withSuspense('reconciliation', <ReconciliationPage />)} />
      <Route path="duplicates" element={withSuspense('duplicates', <DuplicatesPage />)} />
      <Route path="anomalies" element={withSuspense('anomalies', <AnomaliesPage />)} />
      <Route path="annotations" element={withSuspense('annotations', <AnnotationsPage />)} />
      <Route path="metrics/new" element={withMetricSuspense('metrics-new', <MetricEditPage />, 'form')} />
      <Route path="metrics/:metricId/edit" element={withMetricSuspense('metrics-edit', <MetricEditPage />, 'form')} />
      {/* Fact tables live as a tab inside Metrics — create/edit forms first,
          then the two tab list routes. */}
      <Route path="metrics/fact-tables/new" element={withMetricSuspense('fact-tables-new', <FactTableEditPage />, 'form')} />
      <Route path="metrics/fact-tables/:factTableId/edit" element={withMetricSuspense('fact-tables-edit', <FactTableEditPage />, 'form')} />
      <Route path="metrics/fact-tables" element={withMetricSuspense('metrics-fact-tables', <MetricsPage tab="fact-tables" />)} />
      <Route path="metrics" element={withMetricSuspense('metrics-list', <MetricsPage tab="catalog" />)} />
      {/* Legacy fact-tables routes → Metrics › Fact tables tab. */}
      <Route path="fact-tables/new" element={<FactTablesNewRedirect />} />
      <Route path="fact-tables/:factTableId/edit" element={<FactTableEditRedirect />} />
      <Route path="fact-tables" element={<FactTablesRedirect />} />
      <Route path="coverage" element={withSuspense('coverage', <CoveragePage />)} />
      <Route path="concepts" element={withSuspense('concepts', <ConceptsPage />, 'settings')} />
      {/* Docs catalog (F22): `*` is the note's path, so folders and nested
          notes share one Suspense key and never remount the tree. */}
      <Route path="docs/:scope/*" element={withSuspense('docs', <DocsPage />, 'detail')} />
      <Route path="docs" element={withSuspense('docs', <DocsPage />, 'detail')} />
      {/* Data (the scans) — a top-level operational surface, not a settings tab. */}
      <Route path="scans/:scanId" element={withSuspense('scans', <ProjectScansPage />, 'detail')} />
      <Route path="scans" element={withSuspense('scans', <ProjectScansPage />)} />
      {/* Legacy scans paths. Declared before /p/:slug/settings/:tab
          so the pair reads in precedence order; the router ranks the static
          `scans` segment above `:tab` regardless, so DELETING these lines —
          not reordering them — is what drops a bookmark onto
          ProjectSettingsPage, which no longer knows the tab and bounces to
          /p/:slug/events (App.test.tsx pins this). */}
      <Route path="settings/scans/:itemId" element={<ScansRedirect />} />
      <Route path="settings/scans" element={<ScansRedirect />} />
      {/* The project surfaces at their own addresses (#238). One page renders them all, so they share
          a Suspense key and moving between them never remounts the page. */}
      <Route path="event-types/:itemId" element={withSuspense('project-settings', <ProjectSettingsPage surface="event-types" />, 'detail')} />
      <Route path="event-types" element={withSuspense('project-settings', <ProjectSettingsPage surface="event-types" />)} />
      <Route path="meta-fields" element={withSuspense('project-settings', <ProjectSettingsPage surface="meta-fields" />)} />
      <Route path="variables/:itemId" element={withSuspense('project-settings', <ProjectSettingsPage surface="variables" />, 'detail')} />
      <Route path="variables" element={withSuspense('project-settings', <ProjectSettingsPage surface="variables" />)} />
      <Route path="relations" element={withSuspense('project-settings', <ProjectSettingsPage surface="relations" />)} />
      <Route path="branches/:itemId" element={withSuspense('project-settings', <ProjectSettingsPage surface="branches" />, 'detail')} />
      <Route path="branches" element={withSuspense('project-settings', <ProjectSettingsPage surface="branches" />, 'detail')} />
      <Route path="history" element={withSuspense('project-settings', <ProjectSettingsPage surface="history" />)} />
      {/* `:itemId` is the delivery an alert message links to. */}
      <Route path="alerting/:itemId" element={withSuspense('project-settings', <ProjectSettingsPage surface="alerting" />)} />
      <Route path="alerting" element={withSuspense('project-settings', <ProjectSettingsPage surface="alerting" />)} />
      <Route path="audit" element={withSuspense('project-settings', <ProjectSettingsPage surface="audit" />)} />
      {/* Project settings proper: detection renders here, general and
          plan rules hand off to the takeover, and every old
          /settings/<surface>[/:itemId] address redirects (with its query
          string) to the route above. */}
      <Route path="settings/:tab/:itemId" element={withSuspense('project-settings', <ProjectSettingsPage />, 'settings')} />
      <Route path="settings/:tab" element={withSuspense('project-settings', <ProjectSettingsPage />, 'settings')} />
      <Route path="settings" element={withSuspense('project-settings', <ProjectSettingsPage />, 'settings')} />
      <Route index element={<ProjectHomeRedirect />} />
      {/* Project-scoped catch-all. It has to exist separately from the
          global one: only a route under `:slug` puts the param in scope
          for Layout, so an unmatched path under a real project keeps THAT
          project's sidebar and breadcrumb instead of collapsing to the
          workspace shell. */}
      <Route path="*" element={<NotFoundPage />} />
    </>
  )
}

/**
 * /settings index: resume the last-visited section if it's a known config path,
 * otherwise land on Members for an owner or admin (the first workspace section)
 * and on Profile for a member, whose Members page opens on "Only owners and
 * admins can change roles or invite people". Members stays one click away: it
 * is where a member finds out who the admins are.
 */
function SettingsIndexRedirect() {
  const { search } = useLocation()
  const isOwner = useIsOwner()
  let last: string | null = null
  try {
    last = localStorage.getItem(SETTINGS_STORAGE_KEY)
  } catch {
    /* ignore */
  }
  const target = last && /^[a-z/-]+$/.test(last) ? last : isOwner ? 'members' : 'profile'
  // The query string carries `?org=`; dropping it would open the section in
  // whichever organization this tab used last instead of the one linked.
  return <Navigate to={`/settings/${target}${search}`} replace />
}

/**
 * Auth-gated mount of the full-takeover Settings area for a given section.
 *
 * Ctrl+K here is served by the settings shell's own palette, not by the app's
 * `CommandPaletteProvider`: that one scopes itself with `useParams().slug`, no
 * /settings/* route declares one, and its fallback is `projects[0]` — so
 * wrapping the takeover in it searched a project the area was not bound to
 * while offering none of that project's destinations. See
 * components/settings/settings-palette.tsx.
 */
function Takeover({ section }: { section: string }) {
  return (
    <RequireAuth>
      {/* Its own boundary: a section that throws keeps the takeover (and a way
          out of it) instead of blanking the whole app. Reset on navigation. */}
      <RouteErrorBoundary>
        {/* A rail and section skeleton, not a word on a blank screen. */}
        <Suspense fallback={<ShellSkeleton label="Loading settings…" />}>
          <SettingsArea section={section} />
        </Suspense>
      </RouteErrorBoundary>
    </RequireAuth>
  )
}

/**
 * A two-segment section's takeover (`instance/<x>`, `organization/<x>`): reads
 * the section from the route. SettingsArea answers an unknown one.
 */
function TakeoverSub({ group }: { group: string }) {
  const { sub } = useParams<{ sub: string }>()
  return <Takeover section={`${group}/${sub}`} />
}

/** `/settings/<family>` with no section: the family's first one, keeping `?org=`. */
function SettingsFamilyIndex({ group }: { group: string }) {
  const { search } = useLocation()
  const first = group === 'organization' ? 'general' : group === 'platform' ? 'orgs' : 'runtime'
  return <Navigate to={`/settings/${group}/${first}${search}`} replace />
}

/** `/settings/platform/orgs/:orgSlug`: one organization in the platform console. */
function PlatformOrgTakeover() {
  const { orgSlug = '' } = useParams<{ orgSlug: string }>()
  return <Takeover section={`platform/orgs/${orgSlug}`} />
}

/**
 * `/platform[/…]`: the platform console's short address. The console lives in
 * the settings takeover, beside the Platform settings it belongs with, so this
 * only moves the address there (`/platform` itself opens Organizations).
 */
function PlatformRedirect() {
  const { '*': rest = '' } = useParams<{ '*': string }>()
  const section = rest.replace(/\/+$/, '') || 'orgs'
  return <Navigate to={`/settings/platform/${section}`} replace />
}

/**
 * Bare "/" entry. Most accounts have exactly one project, so landing on the
 * multi-project workspace dashboard is a redundant hop. When
 * exactly one project exists we send the user straight into it; with 0 or 2+
 * projects we render the workspace dashboard unchanged. The dashboard stays
 * reachable for single-project users via the stable `/workspace` route, which
 * this redirect never bounces. Auth is already guaranteed by the enclosing
 * RequireAuth, and we reuse the app-wide `['projects']` query so the list is
 * shared (not refetched) with the sidebar and dashboard.
 */
function HomeRoute() {
  const projectsQuery = useQuery(projectsQueryOptions())

  // While the project list is still loading, show the in-Layout page fallback
  // so single-project users never flash the dashboard before redirecting.
  if (projectsQuery.isPending) {
    return <RouteFallback />
  }

  const projects = projectsQuery.data ?? []
  const [only] = projects
  if (projects.length === 1 && only) {
    return <Navigate to={projectHomePath(only.slug)} replace />
  }

  return withSuspense('workspace', <MainPage />)
}

/**
 * Single, always-mounted driver for the browser-tab title. Mounted at the app
 * root (inside AuthProvider, beside <Routes>), it reacts to EVERY navigation —
 * including the full-takeover Settings pages and /auth that render OUTSIDE the
 * app shell (Layout) — so every route gets a descriptive title and none is ever
 * left stale from the previous page. The scheme is in hooks/useDocumentTitle.ts.
 */
function DocumentTitle({ entityTitle }: { entityTitle: string | null }) {
  useDocumentTitle(entityTitle)
  return null
}

/**
 * Holds the entity name a detail page hands the shell (usePageTitle), for
 * DocumentTitle. `children` are created by App, so a name change re-renders
 * only this and the title driver, never the route tree.
 */
function DocumentTitleRoot({ children }: { children: ReactNode }) {
  const [entityTitle, setEntityTitle] = useState<string | null>(null)
  return (
    <DocumentEntityTitleContext.Provider value={setEntityTitle}>
      <DocumentTitle entityTitle={entityTitle} />
      {children}
    </DocumentEntityTitleContext.Provider>
  )
}

export default function App() {
  return (
    <ThemeProvider defaultTheme="dark" storageKey="tripl-ui-theme">
      <AuthProvider>
        <ActiveOrgProvider>
          <DocumentTitleRoot>
            <Routes>
              <Route path="/auth" element={<AuthRoute />} />
              {/* Redeeming an invitation: into a new account signed out, or into
                  the signed-in one (see InviteRoute). */}
              <Route path="/invite/:token" element={<InviteRoute />} />
              {/* The emailed verification link (F20). Public: it works signed
                  out, and signed in it is how an unverified account gets past
                  "Check your inbox". */}
              <Route path="/verify-email" element={withStandaloneSuspense('verify-email', <VerifyEmailPage />)} />
              {/* Extensions' own top-level pages (single sign-on's account
                  link): outside the app shell, each says who may open it. */}
              {extensionRoutes.map(({ path, key, Component }) => (
                <Route key={key} path={path} element={withStandaloneSuspense(key, <Component />)} />
              ))}
              {/* Full-takeover Settings area — its own viewport shell, so each route
                  mounts OUTSIDE the app Layout (no app sidebar) but requires auth. */}
              {/* Behind the session: the first section depends on the role. */}
              <Route path="/settings" element={<RequireAuth><SettingsIndexRedirect /></RequireAuth>} />
              <Route path="/o/:org/settings/*" element={<RequireAuth><OrgSettingsRedirect /></RequireAuth>} />
              {/* Organization, Platform (`instance/<x>`) and the platform
                  console: SettingsArea answers any section, redirecting an
                  unknown one to a page of the family. */}
              {SETTINGS_SUB_ROUTED_FAMILIES.map((family) => (
                <Route key={family} path={`/settings/${family}/:sub`} element={<TakeoverSub group={family} />} />
              ))}
              {/* The bare family address opens its first section, not a 404. */}
              {SETTINGS_SUB_ROUTED_FAMILIES.map((family) => (
                <Route
                  key={`${family}-index`}
                  path={`/settings/${family}`}
                  element={<RequireAuth><SettingsFamilyIndex group={family} /></RequireAuth>}
                />
              ))}
              <Route path="/settings/invitations" element={<Takeover section="invitations" />} />
              <Route path="/settings/members" element={<Takeover section="members" />} />
              <Route path="/settings/api-keys" element={<Takeover section="api-keys" />} />
              <Route path="/settings/profile" element={<Takeover section="profile" />} />
              <Route path="/settings/security" element={<Takeover section="security" />} />
              <Route path="/settings/data-sources" element={<Takeover section="data-sources" />} />
              <Route path="/settings/data-sources/:dsId" element={<Takeover section="data-sources" />} />
              <Route path="/settings/project/general" element={<Takeover section="project/general" />} />
              <Route path="/settings/project/plan-rules" element={<Takeover section="project/plan-rules" />} />
              <Route path="/settings/project/check-runs" element={<Takeover section="project/check-runs" />} />
              <Route path="/settings/project/members" element={<Takeover section="project/members" />} />
              {/* The platform console (F20): one organization. */}
              <Route path="/settings/platform/orgs/:orgSlug" element={<PlatformOrgTakeover />} />
              <Route path="/platform/*" element={<PlatformRedirect />} />
              {/* Legacy → takeover redirects. */}
              {Object.entries(LEGACY_SETTINGS_REDIRECTS).map(([legacy, section]) => (
                <Route
                  key={legacy}
                  path={`/settings/${legacy}`}
                  element={<LegacySettingsRedirect section={section} />}
                />
              ))}
              {/* Legacy project addresses: moved under the organization that
                  holds the project, query string and hash kept. Outside the
                  shell on purpose: Layout resolves `:slug` in the ACTIVE
                  organization and would answer "Project not found" for a
                  project in another one before the redirect could run. Only a
                  session in no organization renders the legacy tree, in the
                  shell nested here. */}
              <Route path="/p/:slug" element={<RequireAuth><LegacyProjectRoute /></RequireAuth>}>
                <Route element={<Layout />}>{projectRoutes()}</Route>
              </Route>
              <Route element={<RequireAuth><Layout /></RequireAuth>}>
                <Route path="/" element={<HomeRoute />} />
                {/* Stable escape: single-project users land in their project from
                    "/", but the portfolio view stays reachable here (never bounced). */}
                <Route path="/workspace" element={withSuspense('workspace', <MainPage />)} />
                {/* One canonical address for the portfolio: the org's own page, not
                    a second URL with the same content. */}
                <Route path="/projects" element={<Navigate to={workspacePath()} replace />} />
                <Route path="/data-sources" element={<Navigate to="/settings/data-sources" replace />} />
                <Route path="/data-sources/:dsId" element={<DataSourceRedirect />} />
                <Route path="/users" element={<Navigate to="/settings/members" replace />} />
                <Route path="/account" element={<Navigate to="/settings/profile" replace />} />
                {/* An organization's own page is its workspace (F20 PR7). */}
                <Route path="/o/:org" element={withSuspense('workspace', <MainPage />)} />
                <Route path="/o/:org/workspace" element={withSuspense('workspace', <MainPage />)} />
                <Route path="/o/:org/p/:slug">{projectRoutes()}</Route>
                <Route path="/o/:org/*" element={<NotFoundPage />} />
                {/* Catch-all: render the app shell + not-found state for any
                    unmatched authed path instead of a blank screen. */}
                <Route path="*" element={<NotFoundPage />} />
              </Route>
            </Routes>
          </DocumentTitleRoot>
        </ActiveOrgProvider>
      </AuthProvider>
      <Toaster />
    </ThemeProvider>
  )
}
