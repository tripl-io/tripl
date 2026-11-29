import { useRef, useState } from 'react'
import { Copy, Send } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Textarea } from '@/components/ui/textarea'
import { useCopyToClipboard } from '@/hooks/useCopyToClipboard'

/**
 * For a member without the owner role who reached a step only an owner can do:
 * the steps written out as text to paste to the owner wherever the team talks.
 * tripl sends nothing itself — the text is the whole hand-off.
 */
export function OwnerInstructionsButton({
  instructions,
  size = 'sm',
}: {
  /** The full message, already addressed to the owner. */
  instructions: string
  size?: 'sm' | 'default'
}) {
  const [open, setOpen] = useState(false)
  const textRef = useRef<HTMLTextAreaElement>(null)
  const { state, copy, reset } = useCopyToClipboard(textRef)

  return (
    <>
      <Button
        type="button"
        variant="outline"
        size={size}
        onClick={() => {
          reset()
          setOpen(true)
        }}
      >
        <Send className="size-3.5" aria-hidden="true" />
        Send instructions to the owner
      </Button>
      {open && (
        <Dialog open={open} onOpenChange={setOpen}>
          <DialogContent className="sm:max-w-lg">
            <DialogHeader>
              <DialogTitle>Instructions for the owner</DialogTitle>
              <DialogDescription>
                Copy this and send it to a project owner in Slack, email or wherever your team talks.
                tripl does not send it for you.
              </DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-2">
              <Textarea
                ref={textRef}
                readOnly
                aria-label="Instructions for the owner"
                value={instructions}
                rows={Math.min(12, instructions.split('\n').length + 1)}
                className="font-mono text-body-sm"
              />
              <p role="status" className="m-0 text-body-sm text-fg-secondary">
                {state === 'copied' && 'Copied to the clipboard.'}
                {state === 'failed' && 'Couldn’t reach the clipboard. The text above is selected — press Ctrl/⌘+C to copy it.'}
              </p>
            </DialogBody>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setOpen(false)}>Close</Button>
              <Button type="button" onClick={() => void copy(instructions)}>
                <Copy className="size-3.5" aria-hidden="true" />
                Copy text
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </>
  )
}
