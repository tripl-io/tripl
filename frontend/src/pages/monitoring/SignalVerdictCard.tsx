import { useId, useState } from 'react'
import { Link } from 'react-router-dom'
import { MessageSquarePlus } from 'lucide-react'

import { Chip } from '@/components/primitives/chip'
import { Button } from '@/components/ui/button'
import { alertingApi } from '@/api/alerting'
import { alertInboxStatusLabel, alertInboxStatusTone } from '@/lib/alertStatus'
import { formatTimestamp } from '@/lib/datetime'
import { rebaseDraft, sameValue } from '@/lib/draftRebase'
import { formatSignalEffect } from '@/lib/monitoring'
import { getAlertingPath } from '@/lib/navigation'
import {
  VERDICT_OPTIONS,
  signalCommentDraft,
  verdictAttribution,
  verdictFieldsReady,
  verdictLabel,
  verdictTone,
  type ReasonChoice,
} from '@/lib/signalVerdict'
import { signalDirectionColor } from '@/lib/statusLexicon'
import type { AlertInboxStatus, MonitoringSignal, SignalVerdictKind } from '@/types'
import { useConfirm } from '@/hooks/useConfirm'
import { VerdictFields } from '@/pages/anomalies/VerdictFields'
import {
  CLEAR_AND_REOPEN_CONFIRM,
  canClearVerdict,
  canSetVerdict,
  clearVerdictLabel,
  clearVerdictReopensIncident,
  signalIncidentId,
  triageScopeOf,
  useSignalTriage,
} from '@/pages/anomalies/signalTriage'
import { OwnersNotify } from '@/pages/alerting/OwnersNotify'
import { ScenarioCoachMark } from '@/demo/ScenarioCoachMark'
import { useDemoScenarioActions } from '@/demo/demoScenarioContext'

/** What saving each verdict does to the incident of a routed signal. */
const INCIDENT_EFFECT: Record<SignalVerdictKind, string> = {
  expected: 'resolves the incident',
  tracking_bug: 'acknowledges the incident',
  false_positive: 'marks the incident a false positive',
  real_issue: 'acknowledges the incident',
}

/**
 * The drilldown's "Signal" card (#254): the verdict on the flagged bucket, set
 * where the signal is investigated rather than only in the inbox.
 *
 * It shows the current verdict with who set it and when, and the incident the
 * signal was routed into (status, and a link to that inbox item) or "Not
 * routed". An editor picks a verdict — expected (with its reason), tracking
 * bug, false positive, real issue — adds a note, and saves; on a routed signal
 * the save updates the incident, which stays the source of truth, so an
 * incident-sourced verdict is changed from here but cleared only in the inbox,
 * and clearing a signal's own verdict on a routed signal reopens its incident
 * (the button says so and asks first).
 * A tracking bug on an event offers the event's discussion, prefilled with the
 * signal. A viewer reads the verdict and the incident, nothing else.
 *
 * Its choice and note are local, seeded from the signal's verdict and re-seeded
 * from a newer bucket or verdict. An unsaved edit is kept: the card stays on the
 * bucket it was written for and offers the newer one instead, or says the signal
 * has closed. With no signal and nothing unsaved it renders nothing. The parent
 * keys it on the scope.
 */
interface VerdictDraft {
  choice: SignalVerdictKind | null
  reason: ReasonChoice
  note: string
}

/** The note the field starts from: an incident's note is not copied onto the signal. */
function ownNote(verdict: MonitoringSignal['verdict']): string {
  return verdict?.source === 'signal' ? (verdict.note ?? '') : ''
}

function draftOf(signal: MonitoringSignal): VerdictDraft {
  const verdict = signal.verdict ?? null
  return {
    choice: verdict?.verdict ?? null,
    reason: verdict?.expected_reason ?? '',
    note: ownNote(verdict),
  }
}

/** What re-seeds the fields: another bucket, or a verdict or incident change on it. */
function seedKeyOf(signal: MonitoringSignal): string {
  return [
    signal.bucket,
    signal.verdict?.verdict ?? '',
    signal.verdict?.created_at ?? '',
    signal.incident?.status ?? signal.incident_status ?? '',
  ].join('|')
}

/** The fields as first seeded from a signal. */
function seededFrom(signal: MonitoringSignal) {
  const seed = draftOf(signal)
  return { key: seedKeyOf(signal), signal, seed, draft: seed }
}

export function SignalVerdictCard({
  slug,
  signal: latest,
  canWrite,
  onOpenComment,
  showFact = true,
}: {
  slug: string
  /** Null once the scope has no open signal. */
  signal: MonitoringSignal | null
  canWrite: boolean
  /** Opens the event's comment composer with this text; event scope only. */
  onOpenComment?: (draft: string) => void
  /**
   * Whether the heading repeats the flagged move ("Spike +82% at 6:00 PM").
   * The event page turns it off: its hero headline and the Volume tab summary
   * already state the move, and a third copy only added noise.
   */
  showFact?: boolean
}) {
  const headingId = useId()
  const reasonHintId = useId()
  const unchangedHintId = useId()
  const triage = useSignalTriage(slug)
  const { notifyStepCompleted } = useDemoScenarioActions()
  const { confirm, dialog } = useConfirm()
  const [stored, setStored] = useState(() => (latest ? seededFrom(latest) : null))
  let state = stored
  const dirty = stored !== null && !sameValue(stored.draft, stored.seed)
  // Adjusted during render, so no frame shows the old bucket's fields.
  if (!latest) {
    if (stored && !dirty) {
      state = null
      setStored(state)
    }
  } else if (!stored) {
    state = seededFrom(latest)
    setStored(state)
  } else if (latest !== stored.signal && (latest.bucket === stored.signal.bucket || !dirty)) {
    const key = seedKeyOf(latest)
    const seed = key === stored.key ? stored.seed : draftOf(latest)
    const draft = key === stored.key
      ? stored.draft
      : dirty
        ? rebaseDraft(stored.draft, stored.seed, seed, { units: [['choice', 'reason']] })
        : seed
    state = { key, signal: latest, seed, draft }
    setStored(state)
  }
  if (!state) return null
  const signal = state.signal
  const { choice, reason, note } = state.draft
  const edit = (next: Partial<VerdictDraft>) =>
    setStored((prev) => prev && { ...prev, draft: { ...prev.draft, ...next } })
  // Once saved or cleared the fields are no longer an unsaved edit, so the
  // refetched verdict, or a newer bucket, may replace them.
  const settle = (sent: VerdictDraft) => setStored((prev) => prev && { ...prev, seed: sent })
  const newer = latest && latest.bucket !== signal.bucket ? latest : null
  const verdict = signal.verdict ?? null

  const incidentId = signalIncidentId(signal)
  const incidentStatus: AlertInboxStatus | null =
    signal.incident?.status ?? signal.incident_status ?? null
  const editable = canWrite && canSetVerdict(signal)
  // The incident chip's text; the link's accessible name starts with it (WCAG 2.5.3).
  const incidentText = `Incident${incidentStatus ? ` · ${alertInboxStatusLabel(incidentStatus)}` : ''}`
  const unchanged =
    verdict !== null
    && choice === verdict.verdict
    && (reason || null) === (verdict.expected_reason ?? null)
    && (note.trim() || null) === (ownNote(verdict).trim() || null)
  const fieldsReady = choice !== null && verdictFieldsReady(choice, reason)
  const ready = fieldsReady && !unchanged
  // Why Save is disabled, said next to it: the reason hint (in the fields) or
  // "No changes to save".
  const saveHintId = !fieldsReady ? reasonHintId : unchanged ? unchangedHintId : undefined
  const hint = VERDICT_OPTIONS.find((option) => option.verdict === choice)?.hint
  const showComment =
    onOpenComment && canWrite && (choice === 'tracking_bug' || verdict?.verdict === 'tracking_bug')

  const save = () => {
    if (!choice || !ready) return
    triage.run(
      signal,
      {
        kind: 'verdict',
        verdict: choice,
        expectedReason: choice === 'expected' && reason !== '' ? reason : null,
        note: note.trim() || null,
      },
      () => {
        settle(state.draft)
        notifyStepCompleted('find-what-broke/give-verdict')
      },
    )
  }

  const clearVerdict = async () => {
    if (clearVerdictReopensIncident(signal) && !(await confirm(CLEAR_AND_REOPEN_CONFIRM))) return
    triage.run(signal, { kind: 'clearVerdict' }, () => settle(state.draft))
  }

  return (
    <section
      aria-labelledby={headingId}
      data-testid="signal-verdict-card"
      className="rounded-card border bg-(--surface) px-4 py-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          <h2 id={headingId} className="text-body font-semibold text-fg">
            Signal
          </h2>
          {showFact && (
            <span className="text-body-sm text-fg-secondary">
              <span style={{ color: signalDirectionColor(signal.direction) }}>
                {signal.direction === 'drop' ? 'Drop' : 'Spike'} {formatSignalEffect(signal)}
              </span>{' '}
              at {formatTimestamp(signal.bucket)}
            </span>
          )}
        </div>
        {incidentId ? (
          <Link
            to={getAlertingPath(slug, { incidentId })}
            className="no-underline"
            aria-label={`${incidentText} — open in Alerts`}
          >
            <Chip tone={incidentStatus ? alertInboxStatusTone(incidentStatus) : 'neutral'}>
              {incidentText}
            </Chip>
          </Link>
        ) : (
          <Chip tone="neutral" variant="outline" title="No alert rule routed this signal to an incident">
            Not routed
          </Chip>
        )}
      </div>

      {newer && (
        <div role="status" className="mt-2 flex flex-wrap items-center gap-2 text-body-sm text-fg-secondary">
          <span>
            A newer signal arrived at {formatTimestamp(newer.bucket)}. Your unsaved verdict is for{' '}
            {formatTimestamp(signal.bucket)}.
          </span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => settle(state.draft)}
          >
            Discard and show the newer signal
          </Button>
        </div>
      )}

      {!latest && (
        <div role="status" className="mt-2 flex flex-wrap items-center gap-2 text-body-sm text-fg-secondary">
          <span>
            This signal has closed. Your unsaved verdict is for {formatTimestamp(signal.bucket)}.
          </span>
          <Button type="button" size="sm" variant="outline" onClick={() => settle(state.draft)}>
            Discard
          </Button>
        </div>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-2 text-body-sm">
        {verdict ? (
          <>
            <Chip tone={verdictTone(verdict.verdict)}>{verdictLabel(verdict)}</Chip>
            <span className="text-fg-tertiary">{verdictAttribution(verdict)}</span>
          </>
        ) : (
          <span className="text-fg-secondary">Needs a verdict.</span>
        )}
      </div>
      {verdict?.note && (
        <p className="mt-1 whitespace-pre-wrap text-body-sm text-fg-secondary">{verdict.note}</p>
      )}

      {/* Who owns what fired (F07, #260). A signal no rule routed reaches no
          one on its own, so an editor can notify its owners from here; a routed
          one is notified from its incident card, where the button lives. */}
      <OwnersNotify
        key={signal.bucket}
        className="mt-2"
        owners={signal.owners}
        scopeType={signal.scope_type}
        canNotify={canWrite && !incidentId}
        notify={() => alertingApi.notifySignalOwners(slug, triageScopeOf(signal))}
        target={signal.scope_name ?? 'this signal'}
      />

      {editable && (
        <div className="mt-3 grid gap-3 border-t pt-3">
          <ScenarioCoachMark step="find-what-broke/give-verdict">
            <div role="group" aria-label="Verdict" className="flex flex-wrap gap-2">
              {VERDICT_OPTIONS.map((option) => (
                <Button
                  key={option.verdict}
                  type="button"
                  size="sm"
                  variant={choice === option.verdict ? 'secondary' : 'outline'}
                  aria-pressed={choice === option.verdict}
                  onClick={() => edit({ choice: option.verdict })}
                >
                  {option.label}
                </Button>
              ))}
            </div>
          </ScenarioCoachMark>
          {choice && (
            <>
              {hint && <p className="text-body-sm text-fg-tertiary">{hint}</p>}
              <VerdictFields
                verdict={choice}
                reason={reason}
                onReasonChange={(next) => edit({ reason: next })}
                note={note}
                onNoteChange={(next) => edit({ note: next })}
                reasonHintId={reasonHintId}
              />
              {incidentId && (
                <p className="text-body-sm text-fg-tertiary">
                  This signal belongs to an incident: saving {INCIDENT_EFFECT[choice]}.
                </p>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  size="sm"
                  disabled={!ready || triage.isPending}
                  aria-describedby={saveHintId}
                  onClick={save}
                >
                  Save verdict
                </Button>
                {canClearVerdict(signal) && (
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={triage.isPending}
                    onClick={() => void clearVerdict()}
                  >
                    {clearVerdictLabel(signal)}
                  </Button>
                )}
                {fieldsReady && unchanged && (
                  <span id={unchangedHintId} className="text-body-sm text-fg-tertiary">
                    No changes to save.
                  </span>
                )}
              </div>
            </>
          )}
        </div>
      )}

      {showComment && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="mt-3"
          onClick={() => onOpenComment?.(signalCommentDraft(signal, note.trim() || verdict?.note))}
        >
          <MessageSquarePlus aria-hidden="true" />
          Open a comment on the event
        </Button>
      )}
      {dialog}
    </section>
  )
}
