import * as React from "react"
import { cn } from "@/lib/utils"

/**
 * The kit radio: a native input (so a group keeps arrow-key navigation and the
 * browser's name grouping) drawn at the same 16px as `Checkbox`, in the accent
 * colour, with the same 24px pointer target. Use it for a pick-one inside a
 * form; keep `RadioCards` for large option blocks.
 */
function Radio({ className, ...props }: Omit<React.ComponentProps<"input">, "type">) {
  return (
    <input
      type="radio"
      data-slot="radio"
      className={cn(
        "hit-target-24 size-4 shrink-0 cursor-pointer accent-[var(--accent-solid)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-50",
        className,
      )}
      {...props}
    />
  )
}

export { Radio }
