import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { PREVIEW_GATE_TEXT } from './sectionTypes'

/**
 * An advanced section, collapsed until asked for.
 *
 * The header carries one line of "what this is for and what happens if you leave
 * it alone" — the form asks 22 questions and eight of them need knowledge of
 * tripl's detection internals that exists nowhere else in the product.
 *
 * `defaultOpen` is computed by each caller from the form state, so editing a
 * config that already uses a section opens it rather than hiding the user's own
 * settings behind a chevron.
 */
export function CollapsibleSection({
  title,
  explanation,
  defaultOpen,
  toggleId,
  sectionId,
  revealOnMount = false,
  readOnly = false,
  children,
}: {
  title: string
  explanation: string
  defaultOpen: boolean
  /** Lets another control open this section (the dry run's flood warning). */
  toggleId?: string
  /** An anchor a link can name (`#scan-limits`). */
  sectionId?: string
  /** Scroll to the section and focus its toggle once, on arrival by link. */
  revealOnMount?: boolean
  /**
   * Lock the fields, not the disclosure: someone who may not edit the scan
   * still opens a section to read it, and a link to `#scan-limits` still
   * lands focus on its toggle.
   */
  readOnly?: boolean
  children: ReactNode
}) {
  const [open, setOpen] = useState(defaultOpen)
  const sectionRef = useRef<HTMLElement>(null)
  const toggleRef = useRef<HTMLButtonElement>(null)
  // Read once: the link is followed on arrival, not on every re-render.
  const [reveal] = useState(revealOnMount)
  useEffect(() => {
    if (!reveal) return
    sectionRef.current?.scrollIntoView?.({ block: 'start' })
    toggleRef.current?.focus({ preventScroll: true })
  }, [reveal])
  const Chevron = open ? ChevronDown : ChevronRight
  return (
    <section
      ref={sectionRef}
      id={sectionId}
      className="mb-5 overflow-hidden rounded-card border border-border bg-surface"
    >
      <button
        ref={toggleRef}
        type="button"
        id={toggleId}
        aria-expanded={open}
        onClick={() => setOpen(current => !current)}
        className="flex w-full items-start gap-3 px-4 py-4 text-left transition-colors hover:bg-[var(--surface-hover)]"
      >
        <div className="min-w-0 flex-1">
          <h3 className="m-0 text-body-sm font-semibold text-fg">
            {title}
          </h3>
          <p className="mt-1 text-body-sm leading-relaxed text-fg-tertiary">
            {explanation}
          </p>
        </div>
        <Chevron className="mt-0.5 size-4 shrink-0 text-fg-subtle" aria-hidden="true" />
      </button>
      {open && (
        <div className="border-t border-border-subtle">
          {/* `disabled` on a fieldset reaches every native control inside it;
              `contents` keeps it out of the layout. */}
          <fieldset disabled={readOnly} className="contents">
            {children}
          </fieldset>
        </div>
      )}
    </section>
  )
}

export function PreviewGate() {
  return (
    <p className="text-body-sm text-fg-tertiary">
      {PREVIEW_GATE_TEXT}
    </p>
  )
}
