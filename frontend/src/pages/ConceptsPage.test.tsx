import { render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import ConceptsPage from './ConceptsPage'
import { PRODUCT_PILLARS } from '@/components/workspace-welcome-pillars'
import { CHANNEL_LABELS } from '@/lib/alertChannels'
import { buildNavGroups } from '@/lib/navigation'

function renderConcepts() {
  return render(
    <MemoryRouter initialEntries={['/p/demo/concepts']}>
      <Routes>
        <Route path="/p/:slug/concepts" element={<ConceptsPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('ConceptsPage', () => {
  it('frames the model with the three Plan / Observe / Govern areas', () => {
    renderConcepts()

    expect(screen.getByRole('heading', { name: 'Concepts' })).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: /How tripl models your plan/ }),
    ).toBeInTheDocument()

    // Each area is named in the concept map and again as a glossary group, so it
    // must appear at least twice.
    for (const area of ['Plan', 'Observe', 'Govern']) {
      expect(screen.getAllByText(area).length).toBeGreaterThanOrEqual(2)
    }
  })

  it('defines several key terms in the glossary', () => {
    renderConcepts()

    const keyTerms = [
      'Events',
      'Event types',
      'Meta fields',
      'Properties',
      'Relations',
      'Alert rules',
      'Signals',
      // The sidebar has an "Anomalies" surface; the glossary that claims to be
      // the naming authority has to define it.
      'Anomalies',
      'Scopes',
      'Reconciliation',
      'Undocumented events',
      'Missing events',
    ]
    for (const term of keyTerms) {
      expect(
        screen.getByRole('heading', { name: term, level: 4 }),
      ).toBeInTheDocument()
    }
  })

  it('ships finished copy — no markdown left in any definition', () => {
    const { container } = renderConcepts()

    // TermRow renders `definition` as a bare text node with no markdown parsing
    // anywhere in the path, so a backtick in the AREAS constant reaches the
    // rendered page as a grave accent. The Events entry shipped
    // "such as `payment_failed`" that way, on the one page whose job is to be
    // the authority on the product's vocabulary.
    expect(container.textContent).not.toContain('`')
  })

  it('does not claim an alert rule raises signals (#238)', () => {
    renderConcepts()

    // The product raises signals from detection on every scan — a project with
    // zero alert rules still shows open signals — so the glossary must not make
    // a rule the cause of a signal. One name for the object: "monitor" and
    // "alert rule" no longer need a sentence explaining they are the same.
    expect(screen.queryByText(/open anomaly raised by a monitor/i)).toBeNull()
    expect(screen.getByText(/no alert rule has to exist for one to appear/i)).toBeInTheDocument()
    expect(screen.getByText(/an alert rule decides which signals matter/i)).toBeInTheDocument()
    expect(screen.queryByText(/name the same object/i)).toBeNull()
  })

  it('defines the nav terms it used to miss, each with an anchor (#238)', () => {
    const { container } = renderConcepts()
    for (const term of [
      'Home',
      'Metrics',
      'Metric points',
      'Fact tables',
      'Coverage',
      'Data sources',
      'Plan history',
      'Detection settings',
      'Incidents',
      'In review',
      'Catalog and monitoring scans',
      'Docs',
      'Expected windows',
      'Duplicates',
    ]) {
      expect(screen.getByRole('heading', { name: term, level: 4 })).toBeInTheDocument()
    }
    expect(container.querySelector('#term-metric-points')).not.toBeNull()
    expect(screen.getByRole('link', { name: 'Open Data sources in the app' })).toHaveAttribute(
      'href',
      '/settings/data-sources',
    )
    expect(screen.getByRole('link', { name: 'Open Expected windows in the app' })).toHaveAttribute(
      'href',
      '/p/demo/annotations',
    )
  })

  it('has no separate Data term: the page is Scans, formerly Data', () => {
    renderConcepts()
    expect(screen.queryByRole('heading', { name: 'Data', level: 4 })).toBeNull()
    const scans = screen.getByRole('heading', { name: 'Scans', level: 4 }).parentElement!.parentElement!
    expect(within(scans).getByText('Formerly Data')).toBeInTheDocument()
  })

  it('defines every item the project sidebar shows, so the two cannot drift', () => {
    // Docs, Annotations and Duplicates reached the sidebar without a glossary
    // row; reading the nav model itself catches the next one.
    renderConcepts()
    for (const group of buildNavGroups('demo', undefined)) {
      for (const item of group.items) {
        expect(
          screen.queryByRole('heading', { name: item.label, level: 4 }),
          `sidebar item "${item.label}" has no glossary row`,
        ).not.toBeNull()
      }
    }
  })

  it('names every alert destination, and the plan terms the way their pages do', () => {
    renderConcepts()
    // Prose, not the picker's labels, but checked against them: a channel added
    // to CHANNEL_LABELS fails here until the glossary names it too.
    const alerting = screen.getByText(/the destinations \(/)
    for (const channel of Object.values(CHANNEL_LABELS)) {
      expect(alerting.textContent ?? '').toMatch(new RegExp(channel, 'i'))
    }
    // Properties are typed ${name} placeholders, not free-standing constants,
    // and relations join fields of event types, not events.
    expect(screen.getByText(/reference as \$\{name\} placeholders/)).toBeInTheDocument()
    expect(screen.queryByText(/thresholds, identifiers, constants/)).toBeNull()
    expect(screen.getByText(/Declared joins between event types/)).toBeInTheDocument()
  })

  it('calls a no-alert window an expected window, and counts the data match in rows', () => {
    renderConcepts()

    // "Planned event" is the plan's own noun; an annotation window that mutes
    // a spike is an expected window, as the Expected windows page calls it.
    expect(screen.getByText(/Windows such as a campaign or a sale in which a spike/)).toBeInTheDocument()
    expect(screen.queryByText(/a note — and planned events/)).toBeNull()
    // The data match counts warehouse rows, not catalog entries.
    expect(screen.getByText(/occurrences \(warehouse rows\) that matched a planned event/)).toBeInTheDocument()
    expect(screen.queryByText(/compares the plan with what actually arrives/)).toBeNull()
  })

  it('uses the app’s American spelling and teaches no event naming convention', () => {
    const { container } = renderConcepts()
    expect(container.textContent).not.toMatch(/colour|organis/i)
    // The New event form dropped "checkout:completed" for teaching one naming
    // convention; the glossary must not keep it alive.
    expect(container.textContent).not.toContain('checkout:completed')
  })

  it('makes each concept-map chip a jump to its glossary row (#238)', () => {
    const { container } = renderConcepts()
    const chip = container.querySelector('a[href="#term-undocumented-events"]')
    expect(chip).toHaveTextContent('Undocumented events')
    expect(container.querySelector('#term-undocumented-events')).not.toBeNull()
  })

  it('keeps the anchors of the old names, so a link written before still lands', () => {
    const { container } = renderConcepts()
    expect(container.querySelector('#term-shadow-events')).not.toBeNull()
    expect(container.querySelector('#term-dead-events')).not.toBeNull()
    // The old names are no longer headings the reader meets.
    expect(screen.queryByRole('heading', { name: 'Shadow events' })).toBeNull()
    expect(screen.queryByRole('heading', { name: 'Dead events' })).toBeNull()
  })

  it('leads with the six first-contact words, ahead of the map', () => {
    renderConcepts()
    const first = screen.getByRole('heading', { name: 'Start with six words', level: 2 })
    const map = screen.getByRole('heading', { name: /How tripl models your plan/ })
    expect(first.compareDocumentPosition(map) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    for (const word of ['Source', 'Event', 'Field', 'Tracking plan', 'Incident', 'Alert']) {
      expect(screen.getByRole('heading', { name: word, level: 3 })).toBeInTheDocument()
    }
  })

  it('maps each renamed word to the name the API still uses', () => {
    renderConcepts()
    // The wrapper and the panel inside it share the name; the outer one is first.
    const [section] = screen.getAllByRole('region', { name: 'Word in the app, name in the API' })
    const table = within(section!).getByRole('table')
    expect(table).toHaveTextContent(/Undocumented events\s*shadow events/)
    expect(table).toHaveTextContent(/Missing events\s*dead events/)
    expect(table).toHaveTextContent(/Alert rule\s*rule, monitor/)
  })

  it('walks one drop from the scan to the delivered message, in order', () => {
    renderConcepts()

    const example = screen.getByRole('region', { name: 'From an event to a notification' })
    const steps = within(example)
      .getAllByRole('listitem')
      .map((item) => item.textContent?.split('.')[0])
    expect(steps).toEqual([
      'Scan',
      'Metric points',
      'Detection',
      'Signal',
      'Alert rule',
      'Incident',
      'Delivered message',
    ])
  })

  it('puts field, meta field and property side by side', () => {
    renderConcepts()

    const section = screen.getByRole('region', { name: 'Field, meta field and property' })
    // The header row and one row per word.
    expect(within(section).getAllByRole('row')).toHaveLength(4)
    expect(section).toHaveTextContent(/Meta field.*No.*owner team/)
    expect(section).toHaveTextContent(/Property.*\$\{product_id\}/)
  })

  it('teaches the scan chain in the glossary, not only on the scan screens', () => {
    renderConcepts()

    expect(screen.getByRole('heading', { name: 'Scans', level: 4 })).toBeInTheDocument()

    // Someone who gets a Telegram alert naming a scan comes here to find out
    // what a scan is. The definition has to reach the thing that messaged them,
    // in the same words the scans list and the scan form use.
    const scans = screen.getByText(/Warehouse queries that add events and fields/)
    expect(scans).toHaveTextContent(/metric points/)
    expect(scans).toHaveTextContent(/records them on a schedule, and anomaly detection works from the same points/)

    // ...and it must not call every scan "scheduled" — a catalog-only scan has
    // no schedule, which is the very thing that makes it catalog-only.
    expect(screen.queryByText(/^Scheduled warehouse queries/)).toBeNull()
  })

  it('links a term to where it lives in the app, scoped to the project slug', () => {
    renderConcepts()

    expect(screen.getByRole('link', { name: 'Open Events in the app' })).toHaveAttribute(
      'href',
      '/p/demo/events',
    )
    expect(
      screen.getByRole('link', { name: 'Open Reconciliation in the app' }),
    ).toHaveAttribute('href', '/p/demo/reconciliation')
    // The rules section of Alerts, not the standalone page: that page
    // rendered the same alert rules under a second noun and was merged in.
    expect(screen.getByRole('link', { name: 'Open Alerts, for Alert rules' })).toHaveAttribute(
      'href',
      '/p/demo/alerting?section=monitors',
    )
  })

  it('starts every link name with the text the link shows', () => {
    renderConcepts()

    // A term that only surfaces somewhere is labelled with that place, as
    // "Open <page>" like every other row (#238). Its name used to be
    // "Open Signals in the app" on a link reading "Anomalies", so "click
    // Anomalies" never reached it.
    const signals = screen.getByRole('link', { name: 'Open Anomalies, for Signals' })
    expect(signals).toHaveAttribute('href', '/p/demo/anomalies')
    for (const link of screen.getAllByRole('link')) {
      const visible = link.firstChild?.textContent ?? ''
      expect(link).toHaveAccessibleName(expect.stringMatching(new RegExp(`^${visible}`)))
    }
  })

  it('names the three areas the way the welcome screen does', () => {
    renderConcepts()

    for (const pillar of Object.values(PRODUCT_PILLARS)) {
      expect(screen.getAllByText(pillar.tagline).length).toBeGreaterThan(0)
    }
  })
})
