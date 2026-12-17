import { Link } from 'react-router-dom'
import { InfoGlyph, InfoIcon, INFO_ICON_CLASS } from '@/components/primitives/info-icon'
import { GLOSSARY_SHORT, type GlossaryTerm, termAnchor } from '@/lib/glossary'
import { currentOrgSlug, projectPath } from '@/lib/navigation'

/**
 * A small info icon beside a term a PM may not know ("Coverage",
 * "Reconciliation", "Fact table"): hover or focus shows the glossary's
 * one-line definition, and a click opens the term's row on the Concepts page
 * (#238). Meant for a PageHeader `titleAddon`.
 *
 * `term` must be the glossary's own spelling (the anchor is derived from it).
 * The definition is read from `lib/glossary` (`GLOSSARY_SHORT`), so the tooltip
 * and the glossary cannot disagree; pass `definition` only for a term not in
 * the glossary yet. Same trigger as InfoTip (`InfoIcon`).
 */
export function TermHint({
  slug,
  term,
  definition,
}: {
  slug: string
  term: GlossaryTerm | (string & {})
  definition?: string
}) {
  const text = definition ?? (GLOSSARY_SHORT as Record<string, string>)[term]
  return (
    <InfoIcon content={text}>
      <Link
        to={projectPath(currentOrgSlug(), slug, `/concepts#${termAnchor(term)}`)}
        aria-label={`What is ${term}? Open in Concepts`}
        className={INFO_ICON_CLASS}
      >
        <InfoGlyph />
      </Link>
    </InfoIcon>
  )
}
