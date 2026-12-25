import { useRef } from 'react'
import { Link } from 'react-router-dom'

import { Chip } from '@/components/primitives/chip'
import { Checkbox } from '@/components/ui/checkbox'
import {
  alertInboxStatusLabel,
  alertInboxStatusTone,
  incidentDirectionGlyph,
  incidentLargestChangeLabel,
  incidentMagnitudeLabel,
  incidentMagnitudeTitle,
  incidentReasonLabel,
  incidentTimeline,
} from '@/lib/alertStatus'
import { breakable } from '@/lib/breakable'
import { formatDateTime, formatRelativeTime } from '@/lib/datetime'
import { getScopeMonitoringPath, getScopeNavigationTarget } from '@/lib/monitoring'
import { currentOrgSlug, projectPath } from '@/lib/navigation'
import { countOf } from '@/lib/plural'
import type { AlertInboxGroup } from '@/types'

import { incidentDeltaBadge, incidentHeadline, incidentItemsLabel } from '../inboxCardLabels'
import { IncidentScopeNames } from '../IncidentScopeNames'

import { NAVIGATION_DESTINATION } from './helpers'

interface IncidentCardHeaderProps {
  slug: string
  group: AlertInboxGroup
  siblings: readonly AlertInboxGroup[]
  canWrite: boolean
  isSelected: boolean
  onSelectChange: (correlationGroupId: string, selected: boolean, extendRange: boolean) => void
  target: string
  reason: string
}

export function IncidentCardHeader({
  slug,
  group,
  siblings,
  canWrite,
  isSelected,
  onSelectChange,
  target,
  reason,
}: IncidentCardHeaderProps) {
  // Whether the shift key was down for the click that is about to change the
  // box. Radix drives `onCheckedChange` from the same click event but hands over
  // no event, and it composes a passed `onClick` BEFORE its own handler — so
  // this is set and then read within one gesture. Keyboard activation (Space)
  // dispatches a click too, with `shiftKey` false, which is the right answer:
  // shift+Space is not a range gesture anywhere.
  const rangeExtendPending = useRef(false)

  const id = group.correlation_group_id
  const scopePath = getScopeMonitoringPath(slug, group)
  // Null whenever `scopePath` is not — it is guarded by that function's
  // complement, so the two can never both have an answer and no
  // card can offer two links to one page. Which page it is decides the wording,
  // so the strings are resolved here rather than assumed to be the event's.
  const navTarget = getScopeNavigationTarget(slug, group)
  const navLink = navTarget && {
    path: navTarget.path,
    label: `view ${NAVIGATION_DESTINATION[navTarget.scope].words}`,
    // Named by the scope, like this row's checkbox and for the same reason: 30
    // links all announced "view event volume" are 30 controls a screen-reader
    // operator cannot tell apart.
    announce: `View ${NAVIGATION_DESTINATION[navTarget.scope].words} for ${target}`,
    title: NAVIGATION_DESTINATION[navTarget.scope].title,
  }
  const headline = incidentHeadline(group)
  const deltaBadge = incidentDeltaBadge(group)
  // With a badge on the title row the change is already on the card, signed and
  // rounded the way Anomalies writes it. The line below then keeps only the
  // counts, and the percent as the alert message printed it moves to the
  // tooltip: "+62%" beside "62.2%" read as two different facts.
  const magnitudeTitle = incidentMagnitudeTitle(group, { withPercent: deltaBadge !== null })
  const largestChange = incidentLargestChangeLabel(group)
  const timeline = incidentTimeline(group)

  return (
    <div className="flex items-start gap-2">
      {/* The leading checkbox, and the ONE thing that turns this list into a
          queue you can sweep. Gated on the same `canWrite` as the
          action row below, and for the same reason: every inbox action is
          editor-only server-side, so a selection a viewer could build is a
          selection nothing on the page would let them spend.

          Named by the SCOPE, through the same `scopeSummary` every action button
          on this card is named by. That is deliberate reuse and not convenience:
          two incidents on one scope differ only in direction or signal kind, and
          a checkbox announced as "Select incident 3 of 12" would be the one
          control on the card that cannot tell them apart. It also means a test
          — and a speech-input user — addresses the checkbox and the buttons
          beside it by the same words.

          Outside the `canWrite &&` block that wraps the actions further down
          because it sits ABOVE the card body in the DOM, not below it; the guard
          is therefore repeated here rather than the block being stretched
          around half the card. */}
      {canWrite && (
        <Checkbox
          className="mt-0.5 shrink-0"
          checked={isSelected}
          onClick={event => {
            rangeExtendPending.current = event.shiftKey
          }}
          onCheckedChange={checked => {
            const extendRange = rangeExtendPending.current
            rangeExtendPending.current = false
            onSelectChange(id, checked === true, extendRange)
          }}
          title="Shift-click to select every incident between this one and the last one you ticked."
          // Names the INCIDENT, not just the scope. Direction is part of the
          // correlation key, so one scope firing both ways is two cards — the
          // sibling line below says exactly that — and two checkboxes both
          // announced "Select checkout_started" are two identical controls a
          // screen-reader operator cannot tell apart. Same reason-then-scope
          // wording as the mute confirmation, so the control and the sentence
          // that follows it name the same thing.
          aria-label={`Select ${reason} on ${target}`}
        />
      )}
      <div className="min-w-0 flex-1">
        {/* The title row: status, then WHAT broke at the card's own
            heading size, then HOW MUCH as a signed badge on the right. It used
            to lead with a row of chips and put the scope on line two as a
            muted, underlined comma list, so nothing on the card supported
            scanning a queue. */}
        <div className="flex items-start gap-2">
          <Chip size="sm" className="mt-px shrink-0" tone={alertInboxStatusTone(group.status)}>
            {alertInboxStatusLabel(group.status)}
          </Chip>
          <div className="min-w-0 flex-1 break-words text-body font-semibold">
            {/* Linked, not just named: the card told you WHAT fired and gave
                you no way to go look at it, so answering "is this real" meant
                leaving for the events page and finding it by hand.
                `break-words`, not `truncate`: at 390px the identity used to
                clip to nine characters while the buttons kept full width. */}
            {scopePath ? (
              <Link to={scopePath} className="hover:underline">
                {headline.primary ? breakable(headline.primary) : 'Unnamed scope'}
              </Link>
            ) : (
              <span>{headline.primary ? breakable(headline.primary) : 'Unnamed scope'}</span>
            )}
            {headline.more > 0 && (
              <>
                {' '}
                <IncidentScopeNames names={group.scope_names} headline={headline} />
              </>
            )}
            {/* A SEPARATE affordance, not the name made clickable.
                A release regression left a quarter of the
                production inbox as dead text: the name-as-link above is the
                substantiating gesture the deny-set in lib/monitoring.ts
                governs, and it is right to withhold it here — but "you cannot
                prove it from there" is not "you may not go there". A distinct
                link with its own words is what makes that difference sayable.

                Both halves of a release regression get it, and they land on
                different pages: an event-scoped one on the event, an
                event-TYPE-scoped one on the event type. `title` carries the
                caveat the visible words have no room for.

                Rendered only when `scopePath` is null, so the structure guards
                the double link too, not only the helper. */}
            {!scopePath && navLink && (
              <>
                {' '}
                {/* Below sm the link takes its own line and drops the dot, so
                    a wrapped title never strands a leading "·". */}
                <span className="text-body-sm font-normal text-fg-tertiary max-sm:block">
                  <span className="max-sm:hidden">{'· '}</span>
                  <Link
                    to={navLink.path}
                    aria-label={navLink.announce}
                    title={navLink.title}
                    className="hover:text-foreground hover:underline"
                  >
                    {navLink.label}
                  </Link>
                </span>
              </>
            )}
          </div>
          {deltaBadge && (
            <Chip
              size="md"
              tone={deltaBadge.tone}
              className="tnum shrink-0 font-semibold"
              title={magnitudeTitle}
            >
              {deltaBadge.label}
            </Chip>
          )}
        </div>
        <div className="mt-1 text-body-sm text-fg-secondary" title={magnitudeTitle}>
          {incidentMagnitudeLabel(group, { withPercent: deltaBadge === null })}
          {largestChange && <> · {largestChange}</>}
        </div>
        {/* The meta row: what kind of signal, how many items, when, and which
            rule on which scan — at 12.5px, not the 10px it was.

            Each fact is ONE child and the separator is drawn before every child
            but the first, as on Reconciliation: a wrapped line then starts with
            "·" and never ends on one. A dot of its own was a flex item that
            wrapped alone, leaving "· 8 items … ·" and "33m ago ·" on a phone.
            They wrap at every width so a phone card stays compact. */}
        <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-body-sm text-fg-secondary [&>*+*]:before:mr-1.5 [&>*+*]:before:content-['·']">
          {/* Allowed to wrap: a multi-kind incident's reason reads "↑ spike ·
              volume + event-type volume + metric + project volume", which as
              one nowrap line ran past the card at 375px. */}
          <span className="break-words">
            {incidentDirectionGlyph(group.direction, group.scope_types)} {reason}
          </span>
          <span
            className="font-medium text-foreground"
            title="One item is one scope's firing in one delivery: a scope that fired again, or a firing carried by a second delivery, counts again."
          >
            {incidentItemsLabel(group)}
          </span>
          <span className="whitespace-nowrap" title={formatDateTime(group.latest_delivery_at)}>
            {formatRelativeTime(group.latest_delivery_at)}
          </span>
          {group.false_positive_count > 0 && (
            <span title="How many times this exact group has already been marked a false positive.">
              marked false positive {countOf(group.false_positive_count, 'time', 'times')}
            </span>
          )}
          <span className="break-words">
            {/* Each rule is linked by ITS OWN id: `rules` pairs id with name, so
                the card can no longer send "Volume rule" to whichever monitor
                sorted first. The monitor page is where the coarse
                mute lives — the one control that fits "silence all of this". */}
            {group.rules.length > 0
              ? group.rules.map((rule, index) => (
                  <span key={rule.id}>
                    {index > 0 && ', '}
                    <Link
                      to={projectPath(currentOrgSlug(), slug, `/monitors/${rule.id}`)}
                      className="hover:text-foreground hover:underline"
                    >
                      {rule.name}
                    </Link>
                  </span>
                ))
              : group.rule_names.join(', ')}
            {group.scan_names.length > 0 && <> on {group.scan_names.join(', ')}</>}
          </span>
        </div>
        {siblings.length > 0 && (
          <div className="mt-1 text-body-sm text-fg-secondary">
            {siblings.map(sibling => (
              <a
                key={sibling.correlation_group_id}
                href={`#incident-${sibling.correlation_group_id}`}
                className="hover:text-foreground hover:underline"
                title="The same scope is also open as a different kind of signal. Silencing one does not silence the other — they are separate suppression keys."
              >
                also here as {incidentReasonLabel(sibling.direction, sibling.scope_types)}
              </a>
            ))}
          </div>
        )}
        <ul
          aria-label="Incident timeline"
          className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-body-sm text-fg-secondary"
        >
          {timeline.map(entry => (
            <li key={entry.key}>{entry.text}</li>
          ))}
        </ul>
      </div>
    </div>
  )
}
