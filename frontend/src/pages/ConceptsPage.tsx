import { Link, useParams } from 'react-router-dom'
import { ArrowRight, type LucideIcon } from 'lucide-react'
import { Chip } from '@/components/primitives/chip'
import { PageContainer } from '@/components/primitives/page-container'
import { Panel } from '@/components/settings/kit'
import { PageHeader } from '@/components/primitives/page-header'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { PRODUCT_PILLARS, type PillarId } from '@/components/workspace-welcome-pillars'
import { FIRST_WORDS, type Term } from '@/lib/firstWords'
import { PLAN_COVERAGE_HELP } from '@/lib/coverage'
import { GLOSSARY_SHORT, termAnchor } from '@/lib/glossary'
import { currentOrgSlug, projectPath } from '@/lib/navigation'

/**
 * The word the app shows, beside the name the API, the CLI and the addresses
 * still use for the same thing. The app was renamed; those were not, so a
 * script, a saved link or an agent keeps working.
 */
const API_NAMES: ReadonlyArray<{ app: string; api: string }> = [
  { app: 'Source', api: 'data source (data_source_id)' },
  { app: 'Tracking plan', api: 'plan (main and plan branches)' },
  { app: 'Undocumented events', api: 'shadow events (/reconciliation/shadow-events)' },
  { app: 'Missing events', api: 'dead events (/reconciliation/dead-events)' },
  { app: 'Alert rule', api: 'rule, monitor (?section=monitors, /monitors/<id>)' },
  { app: 'Property', api: 'variable (/variables)' },
  { app: 'Alert', api: 'delivery' },
]

// The anchor helper lives in lib so pages that link a term (TermHint) do not
// import this page. Re-exported for callers that already import it here.
// eslint-disable-next-line react-refresh/only-export-components
export { termAnchor } from '@/lib/glossary'

type AreaKey = PillarId

type Area = {
  key: AreaKey
  label: string
  tagline: string
  blurb: string
  icon: LucideIcon
  accent: string
  terms: readonly Term[]
}

/**
 * The three jobs tripl is built around. Plan → Observe → Govern is the spine of
 * the whole product: declare what *should* happen, watch what *actually* does,
 * then keep the two in sync. The glossary and the at-a-glance map below are both
 * driven from this one list, and each area's name, tagline and icon come from
 * PRODUCT_PILLARS, which the empty-workspace welcome hero reads too — so the
 * two places that introduce the pillars cannot describe them differently.
 */
const AREAS: readonly Area[] = [
  {
    key: 'plan',
    ...PRODUCT_PILLARS.plan,
    blurb: 'Declare the tracking plan: the events you expect, how they are shaped, and how they relate.',
    accent: 'var(--accent)',
    terms: [
      {
        term: 'Events',
        // No backticks: TermRow prints `definition` as a bare text node, so the
        // grave accents that once wrapped the example rendered as literal
        // characters on the finished reference page. The example names an
        // action, not an event name: the New event form dropped its
        // "e.g. checkout:completed" placeholder because a sample name teaches
        // one naming convention to catalogs that use another, and tripl
        // expects whatever name the app actually sends.
        definition:
          'The plan’s list of events, each with its status, type, fields and history. What an event is: see Event at the top of this page.',
        path: '/events',
      },
      {
        // The Event types page's own description, so the two say the same.
        term: 'Event types',
        definition:
          'Categories that group your events and define their shared fields, ownership and naming.',
        path: '/event-types',
      },
      {
        // Named as the sidebar names it (#238). Not "Schema & fields":
        // an event type's own field definitions are its schema.
        term: 'Meta fields',
        definition:
          'Extra attributes every event carries whatever its type — owner team, Jira ticket, review date. The payload fields an event sends are defined per event type.',
        path: '/meta-fields',
      },
      {
        // What the Properties page and the docs describe: typed placeholders
        // in event field values, not free-standing constants.
        term: 'Properties',
        definition:
          'Typed, reusable values that event field values reference as ${name} placeholders. Each has a type and a description, and optionally documented values and the warehouse columns or JSON paths scans recognize it by.',
        path: '/variables',
      },
      {
        // A relation joins two fields, not two events, as the Relations page
        // and the docs describe it.
        term: 'Relations',
        definition:
          'Declared joins between event types: a field on one holds the same value as a field on another, so drift and coverage can follow the join.',
        path: '/relations',
      },
      {
        term: 'Docs',
        definition:
          "Markdown notes kept next to the plan, for what the plan cannot say: warehouse gotchas, query recipes, how a funnel is meant to be read. Each project has its own, and the organization's are shared. Notes link plan entities as [[event:name]], and agents read them through MCP and the CLI.",
        path: '/docs',
      },
      {
        term: 'Plan branches',
        definition:
          'Isolated copies of the plan you can edit and review before merging, like version-control branches for your tracking plan.',
        path: '/branches',
      },
      {
        term: 'Plan history',
        definition:
          'The snapshots of the plan taken at each merge (and on demand), so you can see what the plan looked like at any point and what changed.',
        path: '/history',
      },
      {
        term: 'In review',
        definition:
          'An event status: the event is proposed and waiting for someone to confirm it. The review count on Home and Events counts these. Not the same as a branch that is ready for review.',
        path: '/events',
        surface: 'Events',
      },
    ],
  },
  {
    key: 'observe',
    ...PRODUCT_PILLARS.observe,
    blurb: 'Watch real traffic against the plan: live volume, the scopes it flows through, and anything anomalous.',
    accent: 'var(--info)',
    terms: [
      {
        // The project's home, named as the sidebar names it (#238). It was
        // "Overview" until the sidebar put it first and called it Home.
        term: 'Home',
        definition:
          "The project's home page: event volume, open signals, top events, source health and the getting-started checklist — the first place to see what your data is doing.",
        path: '/overview',
      },
      {
        term: 'Metrics',
        definition:
          'Numbers tripl computes from your warehouse on a schedule — a count, a sum or a ratio over a fact table — and watches for spikes and drops like event volume.',
        path: '/metrics',
      },
      {
        term: 'Metric points',
        definition:
          'The individual values a monitoring scan or a metric records, one per time bucket. Charts, anomaly detection and alerts are all built on them.',
      },
      {
        term: 'Fact tables',
        definition:
          `${GLOSSARY_SHORT['Fact tables']} A fact is something like an order or a session; the table has a time column and the columns metrics sum or count.`,
        path: '/metrics/fact-tables',
      },
      {
        term: 'Scopes',
        definition:
          `${GLOSSARY_SHORT.Scopes} Signals and alert rules are always scoped.`,
      },
      {
        term: 'Signals',
        definition:
          'An open anomaly at a given scope — a spike or drop tripl found in the volume. Home and the sidebar count them as open signals. Detection is on for a new project. A project created before this change keeps its setting, off until an admin turns it on in Project settings → Monitoring. While it is on, signals are raised on every scan; no alert rule has to exist for one to appear. Alert rules use the word more widely: they also route drifts, release regressions, late sources and lifecycle findings.',
        path: '/anomalies',
        surface: 'Anomalies',
      },
      {
        term: 'Anomalies',
        definition:
          'The page that lists the open volume signals in the project, spikes and drops, newest first. It is the signal inbox — the sidebar badge beside it counts open signals. Drifts, release regressions, late sources and lifecycle findings are not listed on it.',
        path: '/anomalies',
      },
      {
        term: 'Detection settings',
        definition:
          'How sensitive anomaly detection is for this project: the thresholds and minimum volumes a spike or drop must pass before it becomes a signal.',
        path: '/settings/monitoring',
      },
      {
        term: 'Expected windows',
        definition:
          'Windows such as a campaign or a sale in which a spike or drop is expected, so it is not reported as news; the same page lists the markers on the monitoring charts — a deploy, a release, a note. The Expected windows page lists every one in the project, newest first.',
        path: '/annotations',
      },
      {
        // One name for the object (#238). The glossary used to explain
        // that "monitor" and "alert rule" were two words for it.
        term: 'Alert rules',
        definition:
          'Rules layered on top of detection: an alert rule decides which signals matter for a scope and where they are sent, and carries its own live state — firing, warning or healthy. A project with no alert rules still raises signals — it just does not notify anyone about them.',
        path: '/alerting?section=monitors',
        surface: 'Alerts',
      },
      {
        term: 'Incidents',
        definition:
          'A group of signals an alert rule routed to your team, with a triage state: open, acknowledged, resolved or false positive. Signals are what detection found; incidents are the ones somebody owes an answer on.',
        path: '/alerting',
        surface: 'Alerts',
      },
      {
        // Named as the sidebar names the page; it was "Alerting".
        term: 'Alerts',
        definition:
          'Everything that turns a signal into a notification somebody owes an answer on: the incident Inbox, the rules that route, the destinations (Slack, Microsoft Teams, Telegram, PagerDuty, email, webhooks, Jira, Linear) they route to, and the delivery log behind them. One alert is something else: a single message sent to a destination.',
        path: '/alerting',
      },
    ],
  },
  {
    key: 'govern',
    ...PRODUCT_PILLARS.govern,
    blurb: 'Close the gap between plan and traffic: reconcile differences, scan for drift, and keep an audit trail.',
    accent: 'var(--success)',
    terms: [
      {
        term: 'Reconciliation',
        definition:
          `${GLOSSARY_SHORT.Reconciliation} Each difference is adopted, ignored or archived.`,
        path: '/reconciliation',
      },
      {
        term: 'Undocumented events',
        definition:
          'Events arriving in your data that are not in the tracking plan. They surface during reconciliation so you can add them to the plan or dismiss them.',
        path: '/reconciliation',
        surface: 'Reconciliation',
        formerly: ['Shadow events'],
      },
      {
        term: 'Missing events',
        definition:
          'Events in the tracking plan that have stopped arriving. They are candidates for archiving during reconciliation.',
        path: '/reconciliation',
        surface: 'Reconciliation',
        formerly: ['Dead events'],
      },
      {
        term: 'Duplicates',
        definition:
          'Events that look like the same thing under different names. Keep one, and retire the others with it as their successor.',
        path: '/duplicates',
      },
      {
        // The glossary is where someone who does not understand scans arrives on
        // purpose — often straight off a Telegram alert naming one. It has to
        // carry the same chain the scans list, the scan form and a scan's own
        // page carry, in the same words. The old definition named
        // plan coverage and dead events and nothing downstream, and called every
        // scan "scheduled" — which a catalog-only scan is not.
        term: 'Scans',
        definition:
          `${GLOSSARY_SHORT.Scans} A monitoring scan records them on a schedule, and anomaly detection works from the same points.`,
        path: '/scans',
        // The scans list is the sidebar's Scans page, under its old name too.
        formerly: ['Data'],
        showFormerly: true,
      },
      {
        term: 'Catalog and monitoring scans',
        definition:
          'A catalog scan only adds events and fields to the tracking plan. A monitoring scan does that and also records metric points on a schedule, which is what anomaly detection reads.',
        path: '/scans',
        surface: 'Scans',
      },
      {
        term: 'Data sources',
        definition:
          'The warehouse connections (ClickHouse, Postgres, BigQuery, Databricks, Snowflake, Redshift, Trino, Athena, Greenplum…) scans and metrics query. They are shared across the workspace and set up in Settings.',
        path: '/settings/data-sources',
        workspace: true,
      },
      {
        // The Coverage page's own help, so the glossary names the data match
        // in its unit (warehouse rows), not as a second catalog measure.
        term: 'Coverage',
        definition: PLAN_COVERAGE_HELP,
        path: '/coverage',
      },
      {
        term: 'Audit log',
        definition:
          "A chronological record of who changed what in this project's plan, so every adoption, edit, and archive is traceable. Changes outside any project (members, API keys, data sources) are in the organization audit log, part of tripl Enterprise.",
        path: '/audit',
      },
    ],
  },
]

/** One drop followed end to end; the docs' Concepts page tells it at length. */
const EXAMPLE_STEPS: ReadonlyArray<{ step: string; text: string }> = [
  { step: 'Scan', text: 'A monitoring scan reads your events table every hour. See it on Scans.' },
  {
    step: 'Metric points',
    text: 'Each run records the count per hour: about 400, then 100 after a release. See the chart in the event’s monitoring detail.',
  },
  { step: 'Detection', text: 'With detection on in Project settings → Monitoring, tripl finds the hour far below what it expects. No rule is needed. The chart marks it.' },
  { step: 'Signal', text: 'The open anomaly is a drop. See it on Anomalies and in the open-signal count on Home.' },
  { step: 'Alert rule', text: 'A rule for drops of 30% or more matches it. See it on Alerts, under Rules.' },
  {
    step: 'Incident',
    text: 'The routed drop is now an incident: acknowledge, resolve or mute it on Alerts, under Inbox.',
  },
  {
    step: 'Delivered message',
    text: 'Slack receives the event, the direction and the actual and expected counts. It is also listed on Alerts, under Delivery log.',
  },
]

/** Three words that look alike. */
const DATA_WORDS: ReadonlyArray<{ word: string; what: string; where: string; sent: string; example: string }> = [
  {
    word: 'Field',
    what: 'Data an event carries in its payload.',
    where: 'Event types; values on each event',
    sent: 'Yes',
    example: 'price',
  },
  {
    word: 'Meta field',
    what: 'A note your team keeps about an event.',
    where: 'Meta fields; filled in on each event',
    sent: 'No',
    example: 'owner team',
  },
  {
    word: 'Property',
    what: 'A described placeholder for a changing value inside a field value.',
    where: 'Properties',
    sent: 'Not as such: your app sends the value in its place',
    example: '${product_id}',
  },
]

function MapCard({ area }: { area: Area }) {
  const Icon = area.icon
  return (
    <div
      className="flex flex-col rounded-card border p-4 bg-surface border-border"
    >
      <div className="flex items-center gap-2">
        <span
          className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-surface-hover"
        >
          <Icon className="size-4" style={{ color: area.accent }} aria-hidden="true" />
        </span>
        <div className="min-w-0">
          <div className="text-body font-semibold leading-tight">{area.label}</div>
          <div className="text-caption text-fg-tertiary">
            {area.tagline}
          </div>
        </div>
      </div>
      <p className="mt-2.5 text-body-sm leading-relaxed text-fg-tertiary">
        {area.blurb}
      </p>
      {/* Each chip jumps to its glossary row: chips that looked like links
          and did nothing were a dead end (#238). */}
      <div className="mt-3 flex flex-wrap gap-1.5">
        {area.terms.map((t) => (
          <a
            key={t.term}
            href={`#${termAnchor(t.term)}`}
            className="rounded-full no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
          >
            <Chip size="xs" className="cursor-pointer hover:bg-surface-active">
              {t.term}
            </Chip>
          </a>
        ))}
      </div>
    </div>
  )
}

function TermRow({
  term,
  slug,
  headingLevel = 4,
}: {
  term: Term
  slug: string | undefined
  // 3 for the six first words, which sit straight under their h2.
  headingLevel?: 3 | 4
}) {
  const Heading = headingLevel === 3 ? 'h3' : 'h4'
  const href = term.path
    ? term.workspace
      ? term.path
      : slug
        ? projectPath(currentOrgSlug(), slug, `${term.path}`)
        : undefined
    : undefined
  // One label shape for every row, "Open <page>" (#238): most rows said
  // "Open", some named a page, and the right column was ragged.
  const page = term.surface ?? term.term
  const label = `Open ${page}`
  return (
    <div id={termAnchor(term.term)} className="scroll-mt-4 px-4 py-3">
      {/* The anchors of the names a term had before, so an old
          `concepts#term-shadow-events` link still lands on its row. */}
      {term.formerly?.map((name) => (
        <span key={name} id={termAnchor(name)} className="block scroll-mt-4" aria-hidden="true" />
      ))}
      <div className="flex items-baseline justify-between gap-3">
        <Heading className="text-body font-semibold">{term.term}</Heading>
        {href && (
          // The name STARTS with the visible label (WCAG 2.5.3), and
          // says which term sent the reader there when the page is another
          // one's.
          <Link
            to={href}
            className="flex shrink-0 items-center gap-0.5 text-caption font-medium no-underline text-accent"
            aria-label={term.surface ? `${label}, for ${term.term}` : `${label} in the app`}
          >
            {label}
            <ArrowRight className="size-3" aria-hidden="true" />
          </Link>
        )}
      </div>
      <p className="mt-1 text-body-sm leading-relaxed text-fg-tertiary">
        {term.definition}
      </p>
      {term.showFormerly && term.formerly && term.formerly.length > 0 && (
        <p className="mt-1 text-caption text-fg-muted">Formerly {term.formerly.join(', ')}</p>
      )}
    </div>
  )
}

export default function ConceptsPage() {
  const { slug } = useParams<{ slug: string }>()

  return (
    <PageContainer className="space-y-8">
      <PageHeader
        eyebrow="Help & reference"
        title="Concepts"
        description="How tripl models your plan. Three jobs turn a tracking plan into something you can trust: plan what should happen, observe what actually does, and govern the gap between them."
      />

      {/* The six first-contact words, ahead of the map and the full glossary:
          someone who arrives off an alert needs these and nothing else yet. */}
      <section aria-labelledby="first-words-heading" className="space-y-4">
        <h2 id="first-words-heading" className="text-body font-semibold">
          Start with six words
        </h2>
        <Panel>
          <div className="divide-y border-border-subtle">
            {FIRST_WORDS.map((term) => (
              <TermRow key={term.term} term={term} slug={slug} headingLevel={3} />
            ))}
          </div>
        </Panel>
      </section>

      {/* Concept map — the Plan → Observe → Govern spine, with each job's key
          entities listed at a glance. The glossary below defines every term. */}
      <section aria-labelledby="concept-map-heading" className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="concept-map-heading" className="text-body font-semibold">
            How tripl models your plan
          </h2>
          <div
            className="flex items-center gap-1.5 text-caption font-medium text-fg-tertiary"
          >
            {AREAS.map((area, i) => (
              <span key={area.key} className="flex items-center gap-1.5">
                {i > 0 && <ArrowRight className="size-3" aria-hidden="true" />}
                <span>{area.label}</span>
              </span>
            ))}
          </div>
        </div>
        <div className="grid gap-4 md:grid-cols-3">
          {AREAS.map((area) => (
            <MapCard key={area.key} area={area} />
          ))}
        </div>
      </section>

      <Panel
        title="From an event to a notification"
        subtitle="Your app sends checkout_completed, and the count falls after a release."
        headingLevel={2}
      >
        <ol className="list-decimal space-y-2 py-3 pl-9 pr-4 text-body-sm leading-relaxed text-fg-tertiary">
          {EXAMPLE_STEPS.map(({ step, text }) => (
            <li key={step}>
              <span className="font-medium text-fg">{step}.</span> {text}
            </li>
          ))}
        </ol>
      </Panel>

      <Panel title="Field, meta field and property" headingLevel={2}>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead scope="col">Word</TableHead>
              <TableHead scope="col">What it is</TableHead>
              <TableHead scope="col">Where you edit it</TableHead>
              <TableHead scope="col">Does your app send it?</TableHead>
              <TableHead scope="col">Example</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {DATA_WORDS.map((row) => (
              <TableRow key={row.word}>
                <TableCell className="font-medium">{row.word}</TableCell>
                <TableCell className="whitespace-normal text-fg-tertiary">{row.what}</TableCell>
                <TableCell className="whitespace-normal text-fg-tertiary">{row.where}</TableCell>
                <TableCell className="whitespace-normal text-fg-tertiary">{row.sent}</TableCell>
                <TableCell className="text-fg-tertiary">{row.example}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Panel>

      {/* Glossary — grouped by the same three jobs so the vocabulary maps onto
          the model above. Each term links to where it lives, when it has a home. */}
      <section aria-labelledby="glossary-heading" className="space-y-4">
        <h2 id="glossary-heading" className="text-body font-semibold">
          Glossary
        </h2>
        {AREAS.map((area) => (
          // h2 Glossary → h3 area → h4 term: the panels sit under the page's own
          // h2, so they must not flatten the outline back to level 2.
          <Panel key={area.key} title={area.label} subtitle={area.tagline} headingLevel={3}>
            <div className="divide-y border-border-subtle">
              {area.terms.map((term) => (
                <TermRow key={term.term} term={term} slug={slug} />
              ))}
            </div>
          </Panel>
        ))}
      </section>

      {/* For whoever wires tripl into a script or an agent: not first-day
          material, so it sits below the glossary. */}
      <section aria-label="Word in the app, name in the API" className="space-y-4">
        <Panel
          title="Word in the app, name in the API"
          subtitle="The API, the CLI and saved links keep the older names, so nothing that reads them breaks."
          headingLevel={2}
        >
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">In the app</TableHead>
                <TableHead scope="col">In the API, CLI and addresses</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {API_NAMES.map((row) => (
                <TableRow key={row.app}>
                  <TableCell className="font-medium">{row.app}</TableCell>
                  <TableCell className="text-fg-tertiary">{row.api}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Panel>
      </section>
    </PageContainer>
  )
}
