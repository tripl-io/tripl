/**
 * How an event leaves the Review queue. Two controls sit in the bulk bar and
 * both sound like "done", but only one of them is: the queue is the In review
 * status, and "Mark as verified" sets a separate flag that keeps the event
 * here (#238). Said once above the list so nobody verifies 40 events and
 * wonders why the queue did not shrink.
 */
export function ReviewQueueNote({ canWrite = true }: { canWrite?: boolean }) {
  return (
    <p className="mb-3 text-caption text-fg-muted" data-testid="review-queue-note">
      {canWrite ? (
        <>
          Events stay in this queue while their status is In review. Use <strong>Set status</strong>{' '}
          (for example to Ready for dev) to move them out. <strong>Mark as verified</strong> only
          records that someone checked the event and keeps it here.
        </>
      ) : (
        <>
          Events stay in this queue while their status is In review. They leave it when an editor
          changes the status (for example to Ready for dev); marking an event as verified only
          records that it was checked and keeps it here.
        </>
      )}
    </p>
  )
}
