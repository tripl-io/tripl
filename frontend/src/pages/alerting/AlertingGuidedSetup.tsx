import { useState, type ReactNode } from 'react'
import { Check } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { GoToScansButton } from '@/components/first-scan-actions'
import { Panel } from '@/components/settings/kit'
import { ReadOnlyNotice } from '@/components/states'
import { useCanWriteProject } from '@/lib/permissions'
import { cn } from '@/lib/utils'

import type { ChannelMeta } from './channelMeta'
import { QuickAlertsCard } from './QuickAlertsCard'
import type { DestinationChannel } from './constants'

interface AlertingGuidedSetupProps {
  slug: string
  channels: ChannelMeta[]
  /**
   * Whether the project has a scan. Event alerts need a scan, while fact and
   * SQL metric alerts work without one; the checklist explains both and leaves
   * QuickAlertsCard off when there is no scan (its rule excludes metrics).
   */
  hasScans: boolean
  onPickChannel: (channel: DestinationChannel) => void
}

/** One line per channel on its tile: what picking it does. */
const CHANNEL_HINT: Record<DestinationChannel, string> = {
  slack: 'Post to a channel',
  telegram: 'Message a chat or group',
  webhook: 'POST JSON to your endpoint',
  email: 'Send to a list of addresses',
  jira: 'Open an issue per alert',
  linear: 'Open an issue per alert',
  pagerduty: 'Page on-call, resolve on close',
  teams: 'Post a card to a channel',
}

// `available`: not the blocking step, but its control works right now.
type StepState = 'done' | 'current' | 'upcoming' | 'available'

function StepMarker({ n, state }: { n: number; state: StepState }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        'flex size-6 shrink-0 items-center justify-center rounded-full border text-caption font-semibold tnum',
        state === 'done' && 'border-transparent bg-(--success-soft) text-(--success)',
        state === 'current' && 'border-transparent bg-accent-solid text-accent-solid-fg',
        (state === 'upcoming' || state === 'available') && 'border-border bg-surface text-fg-subtle',
      )}
    >
      {state === 'done' ? <Check className="size-3.5" /> : n}
    </span>
  )
}

function Step({
  n,
  state,
  title,
  body,
  children,
}: {
  n: number
  state: StepState
  title: string
  body: string
  children?: ReactNode
}) {
  const stateLabel = state === 'done' ? 'done' : state === 'current' ? 'current step' : state === 'available' ? 'available now' : 'to do'
  return (
    <li className="flex gap-3" aria-current={state === 'current' ? 'step' : undefined}>
      <StepMarker n={n} state={state} />
      <div className="grid min-w-0 flex-1 gap-1">
        <p className={cn('m-0 text-body font-medium', state === 'upcoming' ? 'text-fg-subtle' : 'text-fg')}>
          <span>{title}</span>
          <span className="sr-only">{` (${stateLabel})`}</span>
        </p>
        <p className="m-0 text-body-sm text-fg-subtle">{body}</p>
        {children}
      </div>
    </li>
  )
}

/**
 * The first visit to alerting.
 *
 * With a scan in place there is ONE primary path: the quick card, which
 * creates a destination and a daily-digest rule in a single step. Building it
 * by hand (any of the eight channels, then a rule of your own) sits behind a
 * single link, so the screen never shows two channel pickers at once. Without
 * a scan, event alerts still need one while fact and SQL metric alerts work
 * through manual setup, so the page explains that first and offers the manual
 * picker; there is no quick card (its rule excludes metrics).
 */
export function AlertingGuidedSetup({ slug, channels, hasScans, onPickChannel }: AlertingGuidedSetupProps) {
  // A viewer still sees what alerting is on a project that has none; only the
  // controls that would 403 come off.
  const canWrite = useCanWriteProject()
  const [manualOpen, setManualOpen] = useState(false)

  const channelPicker = canWrite && (
    <div id="guided-manual-channels" className="grid grid-cols-1 gap-2 pt-1 sm:grid-cols-2 lg:grid-cols-3">
      {channels.map(({ channel, label, Icon }) => (
        <button
          key={channel}
          type="button"
          // Named by the channel alone; the one-liner describes it.
          aria-labelledby={`guided-channel-${channel}`}
          aria-describedby={`guided-channel-${channel}-hint`}
          onClick={() => onPickChannel(channel)}
          className="flex items-center gap-3 rounded-card border border-border bg-surface px-3 py-2.5 text-left transition-colors hover:border-(--accent) hover:bg-surface-hover focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
        >
          <span className="flex size-8 shrink-0 items-center justify-center rounded-control bg-bg-sunken">
            <Icon aria-hidden="true" className="size-4" />
          </span>
          <span className="grid min-w-0">
            <span id={`guided-channel-${channel}`} className="text-body-sm font-medium text-fg">{label}</span>
            <span id={`guided-channel-${channel}-hint`} className="truncate text-caption text-fg-subtle">
              {CHANNEL_HINT[channel]}
            </span>
          </span>
        </button>
      ))}
    </div>
  )

  return (
    <Panel
      title="Set up alerting"
      subtitle="No destinations or rules yet"
    >
      <div className="grid gap-5 p-4">
        {!canWrite && (
          <ReadOnlyNotice>
            You have the viewer role in this project, so the first destination is created by an
            editor or owner. Once one exists, incidents and their deliveries show up here for everyone.
          </ReadOnlyNotice>
        )}

        {hasScans ? (
          <>
            <QuickAlertsCard slug={slug} canWrite={canWrite} />
            {canWrite && (
              <div className="grid gap-3">
                <div>
                  <Button
                    type="button"
                    variant="link"
                    size="sm"
                    className="h-auto p-0"
                    aria-expanded={manualOpen}
                    onClick={() => setManualOpen(open => !open)}
                  >
                    {manualOpen ? 'Hide manual setup' : 'Set it up manually'}
                  </Button>
                  <p className="m-0 mt-1 text-body-sm text-fg-subtle">
                    Another destination type (Jira, Linear, PagerDuty, a webhook…) or your own rule. Pick a type,
                    add its details, then choose what should alert.
                  </p>
                </div>
                {manualOpen && <div role="group" aria-label="Pick a destination type">{channelPicker}</div>}
              </div>
            )}
          </>
        ) : (
          <ol className="m-0 grid list-none gap-5 p-0">
            <Step
              n={1}
              state="current"
              title="Connect a data source and run a scan"
              body="Event alerts need a scan. Fact and SQL metric alerts work without one — pick a destination below and add a rule with Metrics enabled."
            >
              {/* The same next step Reconciliation and Anomalies offer. */}
              <div>
                <GoToScansButton slug={slug} />
              </div>
            </Step>
            <Step
              n={2}
              state="available"
              title="Pick a destination type"
              body="Where alerts land. You add its details next, then a rule; nothing is sent until a rule says so."
            >
              {channelPicker}
            </Step>
          </ol>
        )}
      </div>
    </Panel>
  )
}
