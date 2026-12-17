import { InfoGlyph, InfoIcon, INFO_ICON_CLASS } from '@/components/primitives/info-icon'

/**
 * An info icon that shows `help` on hover or focus. A focusable button, not a
 * `title` on a wrapper: a native tooltip reaches neither the keyboard nor a
 * touch screen. Shares its trigger with TermHint (`InfoIcon`).
 *
 * The button's name is short (`label`, default "More information"); the full
 * `help` is the tooltip, which Radix ties to the button with aria-describedby
 * while open. Pass `label` when two tips sit on one page ("About coverage").
 *
 * For an explanation of a figure. A glossary term takes TermHint, which also
 * links to the Concepts page.
 */
export function InfoTip({ help, label = 'More information' }: { help: string; label?: string }) {
  return (
    <InfoIcon content={help}>
      <button type="button" className={INFO_ICON_CLASS} aria-label={label}>
        <InfoGlyph />
      </button>
    </InfoIcon>
  )
}
