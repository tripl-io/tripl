import { MoreVertical, Trash2 } from 'lucide-react'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { IconButton } from '@/components/ui/icon-button'

/**
 * The per-row action menu of the annotation and expected-window lists: one
 * "Actions for X" trigger instead of a bare trash icon beside every row, so a
 * destructive click is two deliberate steps before the confirm.
 */
export function RowDeleteMenu({
  name,
  onDelete,
  disabled = false,
}: {
  /** What the row is called, for the trigger's accessible name. */
  name: string
  onDelete: () => void
  /** Only the row being deleted waits, not every row. */
  disabled?: boolean
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <IconButton
          variant="ghost"
          className="h-7 w-7 shrink-0 text-fg-tertiary"
          disabled={disabled}
          label={`Actions for ${name}`}
        >
          <MoreVertical aria-hidden="true" className="h-3.5 w-3.5" />
        </IconButton>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" sideOffset={6}>
        <DropdownMenuItem className="text-body-sm text-destructive" onSelect={onDelete}>
          <Trash2 aria-hidden="true" />
          Delete
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
