import type { ComponentProps } from "react"
import { formatCompactNumber } from "@/lib/format"
import { cn } from "@/lib/utils"

/**
 * A count on a nav item, tab or bell. Solid red only when `urgent`
 * (unread alerts, open signals); every other count is a quiet neutral pill,
 * so red keeps meaning "look now". Sans + tabular figures, never mono.
 * A number prints with `formatCompactNumber` (142, 1.2k), the same figure the
 * sidebar shows, with no cap; a string prints as is. The owner's accessible
 * name carries the count, since this renders aria-hidden by default.
 */
export function CountBadge({
  count,
  urgent = false,
  className,
  ...props
}: Omit<ComponentProps<"span">, "children"> & {
  count: number | string
  urgent?: boolean
}) {
  const label = typeof count === "number" ? formatCompactNumber(count) : count
  return (
    <span
      data-slot="count-badge"
      aria-hidden="true"
      className={cn(
        "tnum inline-flex h-4 min-w-4 shrink-0 items-center justify-center rounded-full px-1 text-micro font-semibold leading-none",
        urgent ? "bg-destructive text-destructive-foreground" : "bg-surface-active text-fg-muted",
        className,
      )}
      {...props}
    >
      {label}
    </span>
  )
}
