/**
 * The anchor of a term's glossary row on the Concepts page, `term-<id>`, so
 * other pages can deep-link `concepts#term-metric-points` (#238).
 * Here rather than in ConceptsPage so a page linking to a term does not
 * pull the whole glossary page into its chunk.
 */
export function termAnchor(term: string): string {
  return `term-${term.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')}`
}

/**
 * The one-line definition of each term a page hints at (TermHint), keyed by
 * the glossary's own spelling. The tooltip reads from here, so a page never
 * carries a second copy of a definition; the longer Concepts row is the place
 * for detail. Add a term here before hinting it.
 */
export const GLOSSARY_SHORT = {
  Scans:
    'Warehouse queries that add events and fields to your plan; monitoring scans also record the metric points alerts are built on.',
  'Fact tables': 'A saved SQL query over your warehouse, one row per fact, that metrics are defined on.',
  Reconciliation: 'Comparing your plan against the events that actually arrive, and resolving the differences.',
  Coverage: 'The share of active planned events marked implemented.',
  Scopes: 'The level activity and anomalies are measured at: the whole project, an event type, or one event.',
} as const satisfies Record<string, string>

export type GlossaryTerm = keyof typeof GLOSSARY_SHORT
