import { type ReactNode, useId } from 'react'
import { Save } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { SaveBar } from '@/components/forms/SaveBar'
import { cn } from '@/lib/utils'

// ───────── Panel ─────────

export type PanelTone = 'warning' | 'danger'
export type PanelSubtitleTone = 'success' | 'warning' | 'danger' | 'info' | 'neutral' | 'accent'

/**
 * Bordered surface card with a header bar (title + optional subtitle + optional
 * right slot). A tone tints the header (danger/warning soft). The one Panel:
 * the local replicas in BranchesTab, ReconciliationPage, EventTypesTab and the
 * scan screens had drifted (radius, padding, and a header that did not wrap on
 * phones) and are gone. `className` / `bodyClassName` cover what they
 * customised; a panel with neither title nor right slot drops the header.
 *
 * The one section card: `ui/Card` and `SCard` share its
 * geometry. Title 12.5px semibold, subtitle 11.5px; `footer` adds the sunken
 * action bar `SCard` has.
 */
export function Panel({
  title,
  subtitle,
  subtitleTone,
  right,
  tone,
  children,
  footer,
  headingLevel = 2,
  className,
  bodyClassName,
}: {
  /**
   * The section heading. A node, not only a string, so a page whose panel IS
   * the entity can name it in its own style (the branch detail shows the
   * branch name as a mono heading, #243).
   */
  title?: ReactNode
  subtitle?: ReactNode
  subtitleTone?: PanelSubtitleTone
  right?: ReactNode
  tone?: PanelTone
  children: ReactNode
  /** A sunken bar under the body for the section's actions (Save, Test). */
  footer?: ReactNode
  /** 2 under a page's h1 (the usual case); 3 when nested under an h2. */
  headingLevel?: 2 | 3
  /** Extra classes on the card (e.g. spacing). */
  className?: string
  /** Extra classes on the scrolling body. */
  bodyClassName?: string
}) {
  const headingId = useId()
  const Heading = headingLevel === 3 ? 'h3' : 'h2'
  const headerBg = tone ? `var(--${tone}-soft)` : 'transparent'
  const titleColor = tone ? `var(--${tone})` : 'var(--fg)'
  const subtitleColor = subtitleTone ? `var(--${subtitleTone})` : 'var(--fg-subtle)'
  return (
    <section
      className={cn('overflow-hidden rounded-card border', className, 'bg-surface border-border')}
      aria-labelledby={title ? headingId : undefined}
    >
      {/* The header wraps below `sm`-ish widths instead of pinning the right
          slot: callers hand it fixed-width search boxes and selects, and with a
          `shrink-0` slot the title collapsed to 0px while the last filter was
          sliced off by the section's `overflow-hidden`. The
          title keeps a 10rem basis so it never collapses again. */}
      {(title || right) && (
        <header
          className="flex flex-wrap items-center gap-2.5 border-b px-4 py-3"
          style={{ borderColor: 'var(--border-subtle)', background: headerBg }}
        >
          <div className="min-w-0 flex-1 basis-40">
            {/* A real heading, naming the section: panel pages had nothing
                between the h1 and the content, so heading navigation skipped
                every panel and each <section> was unnamed. */}
            {title && (
              <Heading id={headingId} className="m-0 text-body-sm font-semibold" style={{ color: titleColor }}>
                {title}
              </Heading>
            )}
            {subtitle && (
              <div className="mt-0.5 text-caption" style={{ color: subtitleColor }}>
                {subtitle}
              </div>
            )}
          </div>
          {right && (
            <div className="flex min-w-0 max-w-full flex-wrap items-center justify-end gap-2">
              {right}
            </div>
          )}
        </header>
      )}
      {/* Scrolls sideways so a wide table is never clipped by the rounded card
          (see .tripl-panel-body in index.css). */}
      <div data-slot="panel-body" className={cn('tripl-scroll-x tripl-panel-body', bodyClassName)}>
        {children}
      </div>
      {footer && (
        <footer
          data-slot="panel-footer"
          className="flex flex-wrap items-center gap-2.5 border-t px-4 py-3 border-border-subtle bg-bg-sunken"
        >
          {footer}
        </footer>
      )}
    </section>
  )
}

// ───────── Save bar ─────────

/**
 * The one save model for a settings page (SaveBar rules: settings = this bar
 * at the top, authoring forms = `forms/SaveBar` at the bottom, dialogs =
 * `DialogFormFooter`; never two on one page): a bar pinned to the top of
 * the scrolling pane with Discard and Save, so every page with a
 * draft saves the same way. It is the Platform pages' bar, lifted out so Project
 * General can drop its per-card footer Save buttons and use it too.
 *
 * Built on forms/SaveBar's `placement="top"`, so settings and authoring
 * forms share one bar (live status line, 40px touch buttons on phones). The
 * caller owns the draft: `dirty` enables both buttons,
 * `invalid` blocks Save and shows `invalidMessage`, `error` is the last save's
 * failure (announced), `note` says what saving does.
 */
export function SettingsSaveBar({
  note,
  warning,
  error,
  dirty,
  invalid = false,
  invalidMessage = 'Fix the highlighted fields to save.',
  pending = false,
  onDiscard,
  onSave,
  saveLabel = 'Save',
  className,
}: {
  note?: ReactNode
  /** A second, warning-toned line, e.g. "Also unsaved: Email, AI." */
  warning?: ReactNode
  error?: ReactNode
  dirty: boolean
  invalid?: boolean
  invalidMessage?: ReactNode
  pending?: boolean
  onDiscard: () => void
  onSave: () => void
  saveLabel?: string
  className?: string
}) {
  const status =
    note || warning ? (
      <>
        {note && <p className="m-0">{note}</p>}
        {warning && <p className="m-0 mt-1 text-(--warning)">{warning}</p>}
      </>
    ) : undefined
  return (
    <SaveBar placement="top" status={status} error={error} className={className}>
      {invalid && dirty && (
        <span className="text-body-sm text-(--danger)">{invalidMessage}</span>
      )}
      <Button type="button" variant="outline" onClick={onDiscard} disabled={!dirty || pending}>
        Discard
      </Button>
      {/* Both buttons keep the shared disabled surface (button-variants.ts), so
          with nothing to save neither one looks like the live action. */}
      <Button type="button" onClick={onSave} disabled={!dirty || invalid || pending}>
        <Save className="h-3.5 w-3.5" aria-hidden="true" />
        {pending ? 'Saving…' : saveLabel}
      </Button>
    </SaveBar>
  )
}
