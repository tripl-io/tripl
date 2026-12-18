import { GLOSSARY_SHORT } from '@/lib/glossary'

/**
 * The terms pages hint at. Definitions come from `lib/glossary`
 * (`GLOSSARY_SHORT`), so this only picks which terms have a preset. Spread one
 * into a TermHint:
 * `titleAddon={slug && <TermHint slug={slug} {...TERM_HINTS.coverage} />}`.
 */
export const TERM_HINTS = {
  scans: { term: 'Scans', definition: GLOSSARY_SHORT.Scans },
  factTables: { term: 'Fact tables', definition: GLOSSARY_SHORT['Fact tables'] },
  reconciliation: { term: 'Reconciliation', definition: GLOSSARY_SHORT.Reconciliation },
  coverage: { term: 'Coverage', definition: GLOSSARY_SHORT.Coverage },
  scopes: { term: 'Scopes', definition: GLOSSARY_SHORT.Scopes },
} as const satisfies Record<string, { term: string; definition: string }>
