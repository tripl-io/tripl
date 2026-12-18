import * as React from "react"
import { cn } from "@/lib/utils"

/**
 * The kit radio: a native input (so a group keeps arrow-key navigation and the
 * browser's name grouping) drawn at the same 16px as `Checkbox`, in the accent
 * colour, with the same 24px pointer target (carried by a wrapper span). Use it for a pick-one inside a
 * form; keep `RadioCards` for large option blocks.
 */
function Radio({ className, ...props }: Omit<React.ComponentProps<"input">, "type">) {
  return (
    // The target grows on a wrapper: Firefox and Safari draw no ::before on a
    // native input.
    <span className="hit-target-24 inline-flex shrink-0">
      <input
        type="radio"
        data-slot="radio"
        className={cn(
          "size-4 cursor-pointer accent-[var(--accent-solid)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-50",
          className,
        )}
        {...props}
      />
    </span>
  )
}

export { Radio }
