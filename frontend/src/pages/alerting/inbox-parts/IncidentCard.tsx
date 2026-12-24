import { memo, useEffect, useId, useRef, useState } from 'react'

import { MAX_INBOX_NOTE_LENGTH, alertingApi } from '@/api/alerting'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { incidentReasonLabel } from '@/lib/alertStatus'
import { formatDateTime } from '@/lib/datetime'
import { countOf } from '@/lib/plural'
import { cn } from '@/lib/utils'
import type { AlertInboxAction, AlertInboxGroup } from '@/types'

import { noteBudgetLabel } from '../constants'
import { INBOX_PANEL_CLASS, InboxLinkButton } from '../InboxLinkButton'
import { IncidentDeliveries } from '../IncidentDeliveries'
import { IncidentReproduction } from '../IncidentReproduction'
import { IncidentSummary } from '../IncidentSummary'
import { OwnersNotify } from '../OwnersNotify'
import { useNoteDraft, type NoteDraftStore } from '../noteDraftStore'

import { scopeSummary } from './helpers'
import { IncidentCardActions } from './IncidentCardActions'
import { IncidentCardHeader } from './IncidentCardHeader'
import type { InboxActionVariables } from './types'

interface IncidentCardProps {
  slug: string
  group: AlertInboxGroup
  isPinned: boolean
  siblings: readonly AlertInboxGroup[]
  noteDraftStore: NoteDraftStore
  isExpanded: boolean
  toggleIncident: (correlationGroupId: string) => void
  isSelected: boolean
  // `extendRange` is the shift key at click time; the section above owns the
  // list order the range is measured against, so the card only reports it.
  onSelectChange: (correlationGroupId: string, selected: boolean, extendRange: boolean) => void
  onAction: (variables: InboxActionVariables) => void
  // Read from the auth context ONCE by the section above and threaded down, so
  // fifty cards cannot answer the same question fifty different ways.
  canWrite: boolean
  isPending: boolean
  errorMessage: string | null
  focusDeliveryId?: string
  focusItemKey?: string
  // The card `?incident=` named: scrolled into view, ringed and focused once on
  // arrival, so a deep link lands on it and not on whatever the previous page's
  // scroll position happened to show.
  isLinkTarget?: boolean
}

/**
 * Memoized, with every prop the section passes kept stable: an update
 * that concerns one card — its action going pending, its checkbox — re-renders
 * that card and not the other 49–249.
 */
export const IncidentCard = memo(function IncidentCard({
  slug,
  group,
  isPinned,
  siblings,
  noteDraftStore,
  isExpanded,
  toggleIncident,
  isSelected,
  onSelectChange,
  onAction,
  canWrite,
  isPending,
  errorMessage,
  focusDeliveryId,
  focusItemKey,
  isLinkTarget = false,
}: IncidentCardProps) {
  const cardRef = useRef<HTMLDivElement>(null)
  // Once per mount: a poll that re-renders the card must not drag the reader
  // back to it after they scrolled away. `scroll-mt` on the card keeps it clear
  // of the sticky page header; focus is taken without a second scroll.
  useEffect(() => {
    if (!isLinkTarget) return
    const node = cardRef.current
    if (!node) return
    node.scrollIntoView({ block: 'start' })
    node.focus({ preventScroll: true })
  }, [isLinkTarget])
  const noteDraft = useNoteDraft(noteDraftStore, group.correlation_group_id)
  const [muteOpen, setMuteOpen] = useState(false)
  // Open when there is already a note to amend or a draft to finish, collapsed
  // when there is not: 20 identical empty inputs were the widest element in
  // every card and added 20 tab stops to a list nobody was writing on.
  // Drafts outlive a section switch, so a returning reader
  // must not have to re-find the box holding what they typed.
  const [noteOpen, setNoteOpen] = useState(!!group.note || noteDraft.length > 0)
  // Hands the caret to the editor when — and only when — the operator opened it.
  // "Add note" used to cost two clicks and a hunt: reveal the box,
  // then go find it, which is most of what made writing one feel like paperwork.
  //
  // A flag armed by the click and a callback ref that spends it, rather than
  // `autoFocus`, for two independent reasons. `autoFocus` fires on MOUNT, and
  // `noteOpen` also starts true on a card that arrives with a stored note or a
  // surviving draft — so every such card on a 50-row page would race for the
  // caret on load and it would land in whichever one React committed last. And
  // jsx-a11y/no-autofocus rejects the prop outright, correctly: focus moved by a
  // user's own gesture is a different thing from focus seized at page load, and
  // this is the first.
  const noteFocusPending = useRef(false)
  const openNote = () => {
    noteFocusPending.current = true
    setNoteOpen(true)
  }
  // Guarded, because a callback ref re-runs on every render whose identity
  // changed — unguarded, this would drag focus back into the box each time the
  // draft changed, i.e. on every keystroke, from wherever the reader had tabbed.
  const focusNoteWhenOpened = (node: HTMLTextAreaElement | null) => {
    if (!node || !noteFocusPending.current) return
    noteFocusPending.current = false
    node.focus()
  }

  const id = group.correlation_group_id
  const target = scopeSummary(group)
  const reason = incidentReasonLabel(group.direction, group.scope_types)

  // Emptying the box is how a note is DELETED, and it used to be the one
  // gesture the editor refused. The server has always supported it
  // — `_apply_inbox_action_to_state` writes `state.note = note.strip() or None`,
  // so an empty string clears the column, and both request schemas keep the
  // empty string valid for exactly this — but the button was disabled at an
  // empty box and the request omitted the key anyway, so a wrong note was
  // permanent unless someone thought to overwrite it with a correction.
  //
  // The three states are distinct and the button has to name which one it is
  // in, because "Save note" over an empty box reads as a no-op:
  //   text, or text over a stored note → Save note
  //   empty over a stored note         → Clear note   (sends "")
  //   empty, nothing stored            → nothing to do, disabled
  const trimmedNoteDraft = noteDraft.trim()
  const isClearingNote = trimmedNoteDraft.length === 0 && !!group.note
  const canSaveNote = trimmedNoteDraft.length > 0 || isClearingNote
  const noteBudget = noteBudgetLabel(noteDraft.length)

  const runAction = (action: AlertInboxAction, mutedUntil?: string | null) => {
    setMuteOpen(false)
    onAction({ group, action, mutedUntil })
  }
  // Each action's caption is its description, so a screen reader hears the
  // same few words the eye reads under the button.
  const captionId = useId()

  return (
    <div
      id={`incident-${id}`}
      ref={cardRef}
      // Focusable only when a link targets it: a tab stop on every card would
      // be 50 extra stops for one that matters.
      tabIndex={isLinkTarget ? -1 : undefined}
      className={cn(
        'scroll-mt-28 rounded-card border p-3 text-body-sm outline-none',
        isLinkTarget && 'focus-visible:ring-2 focus-visible:ring-[var(--accent)]',
      )}
      style={
        isLinkTarget
          ? { borderColor: 'var(--accent)', boxShadow: '0 0 0 2px var(--accent)' }
          : isPinned
            ? { borderColor: 'var(--accent)' }
            : undefined
      }
    >
      <IncidentCardHeader
        slug={slug}
        group={group}
        siblings={siblings}
        canWrite={canWrite}
        isSelected={isSelected}
        onSelectChange={onSelectChange}
        target={target}
        reason={reason}
      />
      {/* Guarded on the EFFECTIVE flag, not on the timestamp: a lapsed mute
          used to render an "open" badge and "muted until <a date in the past>"
          on the same card.

          There are now THREE cases, and `muted` is the only signal that
          separates two of them, so the outer guard must stay exactly as it is:
            - in force, dated    → muted = true,  muted_until = <future>
            - in force, no end   → muted = true,  muted_until = null
            - lapsed             → muted = false, muted_until = null
          Rewriting this around `muted_until` — the obvious way to make the
          open-ended case render — puts the "Open badge + mute line" card
          straight back. And dropping the inner branch is just as bad the other
          way: an indefinite mute would then say nothing at all, which is the
          silent mute the indefinite-mute row exists to remove.

          The open-ended row keeps status `muted` like any other, so the chip
          and the Muted filter need no special case — but its sort key is frozen
          and it never lapses, so it sinks out of the 30-day window for good and
          that filter is the only route back to its Unmute. */}
      {group.muted && (
        <div className="mt-2 text-body-sm text-fg-secondary">
          {group.muted_until
            ? `muted until ${formatDateTime(group.muted_until)}`
            : 'muted — no end date, until you unmute it'}
        </div>
      )}
      {group.note && (
        <p className="mt-2 whitespace-pre-wrap break-words rounded-sm border-l-2 border-fg-tertiary/30 bg-muted/40 px-2 py-1 text-body-sm">
          {group.note}
        </p>
      )}
      {/* Who owns the affected event type / metric (F07, #260), readable by
          everyone; the one-off email to them is an editor's action. The
          server resolves them off the newest item, the one `scope_type`
          describes. */}
      <OwnersNotify
        className="mt-2"
        owners={group.owners}
        scopeType={group.scope_type}
        canNotify={canWrite}
        notify={() => alertingApi.notifyIncidentOwners(slug, id)}
        target={target}
      />
      {/* ONE link row under the card — Summary, Reproduce, Add note, Show what
          was sent — and what each opens. Every link is an InboxLinkButton, so
          they read as one set; a panel (summary, reproduction form, note box,
          deliveries) is `order-2 basis-full`, which drops it to its own line
          under the action buttons (`order-1`) however many links are drawn.
          DOM order keeps the note box ahead of the action buttons, so a
          keyboard user still meets it before the actions that send it. */}
      <div className="mt-2 flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        {/* A cited summary of the incident (F14, #267). Collapsed and fetched
            only when opened; renders nothing while AI is off. */}
        <IncidentSummary slug={slug} correlationGroupId={id} canWrite={canWrite} className="contents" />

        {canWrite && group.scope_types.some(scope => scope === 'release_regression' || scope === 'event') && (
          <IncidentReproduction
            className="contents"
            initialEvent={group.scope_names.length === 1 ? group.scope_names[0]! : ''}
            append={evidence => {
              const existing = noteDraftStore.get(id) || group.note || ''
              const next = [existing, evidence].filter(Boolean).join('\n\n')
              if (next.length > MAX_INBOX_NOTE_LENGTH) throw new Error('Shorten the incident note before adding evidence.')
              noteDraftStore.set(id, next)
              openNote()
            }}
          />
        )}

        {canWrite && !noteOpen && (
          <InboxLinkButton onClick={openNote}>{group.note ? 'Edit note' : 'Add note'}</InboxLinkButton>
        )}

        <InboxLinkButton aria-expanded={isExpanded} onClick={() => toggleIncident(id)}>
          {isExpanded ? 'Hide' : 'Show'} what was sent (
          {countOf(group.delivery_count, 'delivery', 'deliveries')})
        </InboxLinkButton>

        {/* Omitted, not disabled, for a viewer: five buttons and a note box per
            card, greyed out and unexplained, is a worse page than one that does
            not offer what the API will refuse. The section says why once, at its
            head, and everything above this line — status, scope, magnitude, prior
            decision, the deliveries — is exactly as readable as it is for an
            editor. */}
        {canWrite && (
          <>
            {/* DOM order puts the note FIRST and `order` puts it back underneath:
                the actions used to precede it in the DOM while its placeholder
                promised the text would be "sent with the next action", so a keyboard
                user reached the action first and the note was never sent.
                */}
            {noteOpen && (
              <div className={cn(INBOX_PANEL_CLASS, 'flex flex-col gap-1')}>
                {/* A textarea and not the one-line Input this used to be: the cap
                    is MAX_INBOX_NOTE_LENGTH, and two thousand characters through a
                    28px slot shows about one line of them at a time, so the reader
                    cannot see the sentence they are writing — let alone the pasted
                    error it is quoting. Three rows is the whole of
                    a normal note without turning an untouched card into a form. */}
                <Textarea
                  ref={focusNoteWhenOpened}
                  rows={3}
                  aria-label={`Note on ${target}`}
                  placeholder={group.note ? 'Replace the note…' : 'Why does this matter?'}
                  maxLength={MAX_INBOX_NOTE_LENGTH}
                  value={noteDraft}
                  onChange={event => noteDraftStore.set(id, event.target.value)}
                  // Ctrl/Cmd+Enter, never bare Enter. This is a textarea BECAUSE a
                  // note is prose, so Enter has to go on making paragraphs; the
                  // modifier is the shortcut every comment box already uses, which
                  // is why it needs no teaching — and the button says so anyway.
                  onKeyDown={event => {
                    if (!(event.metaKey || event.ctrlKey) || event.key !== 'Enter') return
                    if (isPending || !canSaveNote) return
                    event.preventDefault()
                    runAction('note')
                  }}
                  className="min-h-0 w-full py-1.5"
                />
                <div className="flex flex-wrap items-center gap-2">
                  {/* An explicit save, because a note used to be reachable only as a
                      passenger on an action — so writing down WHY something was a
                      false positive meant first undoing the false positive.
                      `note` moves no status and stamps no
                      `acted_at`. */}
                  <Button
                    size="sm"
                    variant="outline"
                    className="max-sm:h-9 max-sm:px-3"
                    title="Ctrl+Enter (⌘+Enter on a Mac) saves without leaving the box."
                    disabled={isPending || !canSaveNote}
                    onClick={() => runAction('note')}
                  >
                    {isClearingNote ? 'Clear note' : 'Save note'}
                  </Button>
                  {noteBudget && (
                    // `role="status"`: it appears mid-sentence, while the reader is
                    // looking at their own typing rather than at the row below it.
                    <span role="status" className="text-caption text-fg-tertiary">
                      {noteBudget}
                    </span>
                  )}
                </div>
              </div>
            )}

            <IncidentCardActions
              group={group}
              target={target}
              isPending={isPending}
              muteOpen={muteOpen}
              setMuteOpen={setMuteOpen}
              onRunAction={runAction}
              captionId={captionId}
            />
          </>
        )}

        {/* Inside the failing card, not once below all twenty of them. */}
        {errorMessage && (
          <p role="alert" className="order-1 basis-full text-body-sm text-destructive">
            {errorMessage}
          </p>
        )}

        {/* "What was sent" belongs to the incident, not to a
            second list: the message a reader is holding and the
            buttons that act on it are now the same card. */}
        {isExpanded && (
          <div className={INBOX_PANEL_CLASS}>
            <IncidentDeliveries
              slug={slug}
              correlationGroupId={id}
              focusDeliveryId={focusDeliveryId}
              focusItemKey={focusItemKey}
            />
          </div>
        )}
      </div>
    </div>
  )
})
