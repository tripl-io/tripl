import { Chip } from '@/components/primitives/chip'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { PRODUCT_STORY, WELCOME_PILLARS } from '@/components/workspace-welcome-pillars'
import { DEMO_PROVISION_ESTIMATE } from '@/demo/provisioningPhases'
import { CONCEPTS_DOCS_URL } from '@/lib/docsSite'
import { joinNames } from '@/lib/projectContacts'
import { ExternalLink, Plus, Sparkles, Users } from 'lucide-react'

interface WorkspaceWelcomeProps {
  /**
   * The viewer is a member who sees a project only once they are added to it:
   * not an owner or admin, in an organization whose default project access is
   * none. Their list can be empty while the team's projects exist.
   */
  memberSeesOnlyAddedProjects: boolean
  /**
   * Who can add the member to a project: the organization's owners and
   * admins, by name. Undefined (not loaded, or empty) says "an organization
   * owner or admin" instead.
   */
  ownerNames?: readonly string[]
  isProvisioningDemo: boolean
  onGenerateDemo: () => void
  /** Absent where blank projects are not offered (a public demo). */
  onCreateProject?: () => void
}

/**
 * Post-registration welcome hero for the empty workspace:
 * explains what tripl is and offers the two ways in — a generated demo or an
 * empty project. Replaces the all-zero stat band until the first project exists.
 *
 * A member who sees only the projects they were added to reads it differently:
 * they were usually told "from now on you use this" and expect the team's
 * project, not a blank instance. For them the access note comes first, naming
 * who to ask, and the demo and a project of their own drop to two links under
 * it, so the first thing on the screen is not an invitation to make a second
 * copy of a project that already exists.
 */
export function WorkspaceWelcome({
  memberSeesOnlyAddedProjects,
  ownerNames,
  isProvisioningDemo,
  onGenerateDemo,
  onCreateProject,
}: WorkspaceWelcomeProps) {
  // Gaps, not `space-y-*`: Tailwind v4 emits the space utilities at zero
  // specificity, so the children's `m-0` cancelled them and the hero's lines
  // and the cards' text sat flush against each other.
  return (
    <section className="flex flex-col gap-10 py-6">
      {memberSeesOnlyAddedProjects && (
        <MemberAccessNote
          ownerNames={ownerNames}
          isProvisioningDemo={isProvisioningDemo}
          onGenerateDemo={onGenerateDemo}
          onCreateProject={onCreateProject}
        />
      )}

      <div className="mx-auto flex max-w-2xl flex-col items-center gap-4 text-center">
        {/* The sign-in page tells the same story from the same words. */}
        <Chip tone="accent" size="sm">
          {PRODUCT_STORY.eyebrow}
        </Chip>
        <h2 className="m-0 text-display font-semibold leading-tight tracking-[-0.02em]">
          {PRODUCT_STORY.headline}
        </h2>
        <p className="m-0 text-lead text-fg-secondary">
          tripl is the single place where your team writes down what you <em>intend</em> to track,
          checks it against what your apps are <em>actually</em> sending, and gets a heads-up the
          moment the numbers start to look wrong.
        </p>
        <p className="m-0 max-w-xl text-body-sm text-fg-tertiary">
          No new SDK to ship and nothing to re-instrument — tripl connects to the data warehouse
          you already have (ClickHouse, BigQuery, Databricks, Snowflake, Redshift, Trino, Athena, Greenplum, or PostgreSQL) and only ever reads from it.
        </p>
      </div>

      {!memberSeesOnlyAddedProjects && (
      <div className="mx-auto flex max-w-2xl flex-col justify-center gap-x-10 gap-y-5 sm:flex-row sm:items-start">
        <div className="flex flex-col gap-2 sm:items-center sm:text-center">
          {/* Empty-state CTAs take the large control size. */}
          <Button size="lg" onClick={onGenerateDemo} disabled={isProvisioningDemo}>
            <Sparkles className="size-3.5" aria-hidden="true" />
            {isProvisioningDemo ? 'Generating…' : 'Generate demo project'}
          </Button>
          <p className="m-0 max-w-[280px] text-caption text-fg-tertiary">
            Builds a complete example in {DEMO_PROVISION_ESTIMATE} — local synthetic data, real
            scans and alert rules. Reset or delete it any time.
          </p>
        </div>
        {onCreateProject && (
          <div className="flex flex-col gap-2 sm:items-center sm:text-center">
            <Button size="lg" variant="outline" onClick={onCreateProject}>
              <Plus className="h-3.5 w-3.5" />
              New project
            </Button>
            <p className="m-0 max-w-[280px] text-caption text-fg-tertiary">
              Start empty or from an industry template, then connect your own warehouse.
            </p>
          </div>
        )}
      </div>
      )}

      {/* The pillars and the schedule are for whoever sets tripl up. A member
          who never chose the tool gets the note above and the hero only. */}
      {!memberSeesOnlyAddedProjects && (
      <>
      <div className="grid gap-4 lg:grid-cols-3">
        {WELCOME_PILLARS.map((pillar) => (
          <Card key={pillar.id}>
            <CardContent className="flex flex-col gap-3">
              <div className="flex items-center gap-2.5">
                <div
                  className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-accent-soft text-accent"
                >
                  <pillar.icon className="h-4 w-4" />
                </div>
                <p
                  className="m-0 micro-label text-fg-tertiary"
                >
                  {pillar.eyebrow}
                </p>
              </div>
              <div className="flex flex-col gap-1.5">
                <h3 className="m-0 text-heading font-semibold tracking-tight">{pillar.title}</h3>
                <p className="m-0 text-body-sm leading-[1.55] text-fg-secondary">
                  {pillar.description}
                </p>
              </div>
            </CardContent>
          </Card>
        ))}
      </div>

      <div
        className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 rounded-card border px-4 py-3 text-center text-body-sm bg-surface border-border text-fg-secondary"
      >
        {/* Not "the loop your real project runs": on this screen the reader
            has no project yet. */}
        <span>
          What a project does on a schedule: scan the warehouse → learn each event&apos;s normal
          volume → alert when it breaks.
        </span>
        <a
          href={CONCEPTS_DOCS_URL}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-1 font-medium hover:underline text-accent"
          // It leaves the app, so it says so — visibly with the icon, and to a
          // screen reader in a name that starts with the visible label.
          aria-label="Read the concepts (opens in a new tab)"
        >
          Read the concepts
          <ExternalLink className="h-3 w-3" aria-hidden="true" />
        </a>
      </div>
      </>
      )}
    </section>
  )
}

/**
 * The member's first block: why the list is empty and who to ask, then the
 * demo and a project of their own as plain links. An empty list is not an
 * empty organization for a member: the team's projects stay out of it until
 * someone adds them.
 */
function MemberAccessNote({
  ownerNames,
  isProvisioningDemo,
  onGenerateDemo,
  onCreateProject,
}: Pick<WorkspaceWelcomeProps, 'ownerNames' | 'isProvisioningDemo' | 'onGenerateDemo' | 'onCreateProject'>) {
  const names = ownerNames ? joinNames(ownerNames, 3, 'or') : ''
  const linkClass =
    'inline-flex items-center gap-1 font-medium text-accent hover:underline disabled:cursor-default disabled:no-underline disabled:opacity-60'
  return (
    <div className="mx-auto flex w-full max-w-2xl flex-col gap-3 rounded-card border px-4 py-4 bg-surface border-border">
      <div className="flex items-start gap-2.5">
        <Users className="mt-0.5 h-4 w-4 shrink-0 text-fg-tertiary" aria-hidden="true" />
        <div className="flex flex-col gap-1">
          <h2 className="m-0 text-heading font-semibold">
            You see a project here once you are added to it
          </h2>
          <p className="m-0 text-body-sm text-fg-secondary">
            If your team already has projects, ask{' '}
            {/* The organization's owners and admins, the people who can. */}
            {names ? (
              <strong className="font-medium text-foreground">{names}</strong>
            ) : (
              'an organization owner or admin'
            )}{' '}
            to add you under Settings › Project › Access.
          </p>
        </div>
      </div>
      <p className="m-0 flex flex-wrap items-center gap-x-4 gap-y-1 pl-[26px] text-body-sm text-fg-tertiary">
        <span>Meanwhile:</span>
        <button type="button" onClick={onGenerateDemo} disabled={isProvisioningDemo} className={linkClass}>
          <Sparkles className="size-3.5" aria-hidden="true" />
          {isProvisioningDemo ? 'Generating…' : 'Try a demo project'}
        </button>
        {onCreateProject && (
          <button type="button" onClick={onCreateProject} className={linkClass}>
            <Plus className="h-3.5 w-3.5" aria-hidden="true" />
            Start a project of your own
          </button>
        )}
      </p>
    </div>
  )
}
