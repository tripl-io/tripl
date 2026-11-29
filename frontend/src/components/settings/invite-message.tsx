import { useEffect, useRef } from 'react'
import { Copy } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { useCopyToClipboard } from '@/hooks/useCopyToClipboard'

const COPIED_RESET_MS = 2000

export interface InviteMessageFieldProps {
  /** The paste-ready text, link included (`inviteMessage` in `lib/firstContact`). */
  value: string
  /** A copy of the message is a copy of the link it carries. */
  onCopied?: () => void
}

/**
 * The invitation as a message the inviter pastes into Slack, Telegram or an
 * email of their own: who tripl is for and that there is nothing to set up,
 * then the link. A bare link from a colleague says nothing about why to open
 * it, and an instance without SMTP sends no email at all.
 *
 * Read-only and selected on focus, like the link field above it; with no
 * clipboard the text is selected for Ctrl/⌘+C and the field says so.
 */
export function InviteMessageField({ value, onCopied }: InviteMessageFieldProps) {
  const ref = useRef<HTMLTextAreaElement>(null)
  const { state, copy, reset } = useCopyToClipboard()

  useEffect(() => {
    if (state !== 'copied') return
    const timer = window.setTimeout(reset, COPIED_RESET_MS)
    return () => window.clearTimeout(timer)
  }, [state, reset])

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <label htmlFor="invite-message" className="text-body-sm font-medium">
          Message to send with it
        </label>
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => {
            void copy(value).then((copied) => {
              if (copied) {
                onCopied?.()
                return
              }
              ref.current?.focus()
              ref.current?.select()
            })
          }}
        >
          <Copy aria-hidden="true" className="size-3.5" />
          {state === 'copied' ? 'Copied' : 'Copy message'}
        </Button>
      </div>
      <Textarea
        id="invite-message"
        ref={ref}
        readOnly
        rows={6}
        value={value}
        onFocus={(event) => event.currentTarget.select()}
        onCopy={onCopied}
        className="resize-none text-caption"
      />
      <p role="status" className="sr-only">
        {state === 'copied' ? 'Message copied to the clipboard.' : ''}
      </p>
      {state === 'failed' && (
        <p role="alert" className="text-caption text-danger">
          Couldn’t reach the clipboard. The message above is selected — press Ctrl/⌘+C to copy it.
        </p>
      )}
    </div>
  )
}
