import type { ReactNode } from 'react'
import { AlertCircle, AlertTriangle, Info } from 'lucide-react'
import { cn } from '@/lib/utils'

export type InlineAlertTone = 'error' | 'warning' | 'info'

const TONE = {
  error: { box: 'border-danger/40 bg-danger-soft', icon: 'text-danger', Icon: AlertCircle, role: 'alert' as const },
  warning: { box: 'border-warning/40 bg-warning-soft', icon: 'text-warning', Icon: AlertTriangle, role: 'status' as const },
  info: { box: 'border-border bg-bg-sunken', icon: 'text-fg-tertiary', Icon: Info, role: 'status' as const },
}

/**
 * The one inline message for forms, dialogs and auth screens: a failed submit
 * (`error`, announced as an alert), a caution (`warning`) or a note (`info`).
 * Replaces the hand-made red boxes and amber paragraphs. Field-level problems
 * belong to `Field error` / `FieldError`; this is for the form as a whole.
 * Keep the text to one or two short sentences.
 */
export function InlineAlert({
  tone = 'error',
  title,
  children,
  action,
  className,
}: {
  tone?: InlineAlertTone
  title?: string
  children?: ReactNode
  /** A link or small button after the text. */
  action?: ReactNode
  className?: string
}) {
  const t = TONE[tone]
  return (
    <div
      role={t.role}
      data-slot="inline-alert"
      data-tone={tone}
      className={cn('flex items-start gap-2.5 rounded-card border px-3 py-2.5 text-body-sm', t.box, className)}
    >
      <t.Icon className={cn('mt-0.5 size-3.5 shrink-0', t.icon)} aria-hidden="true" />
      <div className="min-w-0 flex-1 text-fg-secondary">
        {title && <p className="m-0 font-medium text-fg">{title}</p>}
        {children && <div className={title ? 'mt-0.5' : undefined}>{children}</div>}
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  )
}
