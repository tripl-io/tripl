import { UsedBySection } from '@/components/dependencies/UsedBySection'
import { DocNotesSection } from '@/components/docs/DocNotesSection'
import EventPhotosSection from '@/components/event-photos-section'
import { EventSpecCard } from '@/components/EventSpecCard'
import type { MonitoringScope } from '@/lib/monitoring'
import { EventHealthCard } from '@/pages/events/EventHealthCard'
import { EventPropertiesGrid } from '@/pages/events/EventPropertiesGrid'
import { EventValueDriftPanel } from '@/pages/events/EventValueDriftPanel'
import { PropertyDriftList } from '@/pages/events/PropertyDriftList'
import type {
  Event as TEvent,
  EventChange,
  EventType,
  FieldDefinition,
  MetaFieldDefinition,
  MetricDefinitionDetailResponse,
  Variable,
} from '@/types'
import { EventDiscussion } from '../event/EventDiscussion'
import { EventFieldsTable } from '../event/EventFieldsTable'
import { EventSideColumn } from '../event/EventSideColumn'
import { EventWarehouseSql } from '../event/EventWarehouseSql'
import type { CommentDraft } from '../useCommentDraftHandoff'

const EMPTY_VARIABLES: Variable[] = []

export interface MonitoringDetailLowerSectionsProps {
  slug: string | undefined
  scope: MonitoringScope
  scopeId: string
  branchId: string | null
  isEventScope: boolean
  canWrite: boolean
  event: TEvent | undefined
  eventType: EventType | undefined
  eventPropertyIds: string[] | undefined
  fieldDefMap: Map<string, FieldDefinition>
  metaFieldMap: Map<string, MetaFieldDefinition>
  variables: Variable[] | undefined
  history: EventChange[] | undefined
  historyError: unknown
  onRetryHistory: () => void
  metricDefinition: MetricDefinitionDetailResponse | undefined
  commentDraft: CommentDraft | null
}

export function MonitoringDetailLowerSections({
  slug,
  scope,
  scopeId,
  branchId,
  isEventScope,
  canWrite,
  event,
  eventType,
  eventPropertyIds,
  fieldDefMap,
  metaFieldMap,
  variables,
  history,
  historyError,
  onRetryHistory,
  metricDefinition,
  commentDraft,
}: MonitoringDetailLowerSectionsProps) {
  return (
    <>
      {/* The chart and its tabs lead; the definition (fields, properties, SQL,
          spec) follows. The spec used to move above the chart for an event not
          yet live and below the fields once it was, so the page changed shape
          with the status and the spec could be mounted in either place. */}
      {isEventScope && event && (
        // grid-cols-1 is minmax(0, 1fr): an auto column grew to the Fields
        // table's width on a phone and the page scrolled sideways.
        <div className="grid grid-cols-1 items-start gap-[14px] lg:grid-cols-[1.5fr_1fr] [&>*]:min-w-0">
          {/* Fields and the property list share the left column: the side
              column runs longer than the Fields table alone, which left a
              dead area beneath it. The property list (F23) is read-only here:
              it is edited on the event's own page. */}
          <div className="space-y-[14px]">
            <EventFieldsTable eventType={eventType} event={event} fieldDefMap={fieldDefMap} />
            {slug && (
              <EventPropertiesGrid
                slug={slug}
                branchId={branchId}
                eventId={event.id}
                threshold={event.required_presence_threshold ?? null}
                canWrite={false}
                projectVariables={variables ?? EMPTY_VARIABLES}
                fieldValues={event.field_values}
              />
            )}
          </div>
          <EventSideColumn
            slug={slug ?? ''}
            event={event}
            eventType={eventType}
            history={history}
            historyError={historyError}
            onRetryHistory={onRetryHistory}
            metaFieldMap={metaFieldMap}
          />
        </div>
      )}

      {isEventScope && event && slug && (
        <EventWarehouseSql slug={slug} branchId={branchId} eventId={event.id} />
      )}

      {isEventScope && event && slug && (
        <div id="event-section-spec" className="scroll-mt-16">
          <EventSpecCard slug={slug} event={event} eventType={eventType} />
        </div>
      )}

      {/* The event's health score and its breakdown (F15, #268). Main-plan
          only: the card renders nothing on a branch or for an archived event. */}
      {scope === 'event' && scopeId && slug && (
        <EventHealthCard slug={slug} eventId={scopeId} status={event?.status} />
      )}

      {/* What depends on this event or metric (#257): the metrics built on the
          event, the alert rules filtered on or scoped to either. The event is
          read on the branch on screen; a metric is project-level, so main. */}
      {isEventScope && event && slug && (
        <UsedBySection slug={slug} entity={{ kind: 'event', id: event.id }} branchId={branchId} />
      )}
      {scope === 'metric' && slug && metricDefinition && (
        <UsedBySection slug={slug} entity={{ kind: 'metric', id: scopeId }} branchId={null} />
      )}
      {/* Docs-catalog notes that link to this event by name (F22). Links
          resolve against main, so the card is for the main plan only. */}
      {scope === 'event' && event && slug && branchId === null && (
        <DocNotesSection slug={slug} kind="event" name={event.name} />
      )}
      {/* …and to this catalog metric (F24); metrics are project-level. */}
      {scope === 'metric' && slug && metricDefinition && (
        <DocNotesSection slug={slug} kind="metric" name={metricDefinition.name} />
      )}

      {/* A viewer reads the drift without the review buttons, as on the
          property's page and in the property-drift list below. */}
      {scope === 'event' && scopeId && (
        <EventValueDriftPanel slug={slug!} eventId={scopeId} canWrite={canWrite} />
      )}
      {/* Property drift (F23): detected against main, and Accept edits main. */}
      {scope === 'event' && scopeId && branchId === null && (
        <PropertyDriftList
          slug={slug!}
          eventId={scopeId}
          variableIds={eventPropertyIds}
          readOnly={!canWrite}
        />
      )}
      {scope === 'event' && scopeId && (
        <EventPhotosSection slug={slug!} eventId={scopeId} />
      )}
      {scope === 'event' && scopeId && (
        // The hero's "Discussion" chip scrolls here.
        <div id="event-discussion" className="scroll-mt-16">
          <EventDiscussion
            // Remounted per hand-over: the composer reads its draft once.
            key={commentDraft?.seq ?? 0}
            slug={slug!}
            eventId={scopeId}
            initialBody={commentDraft?.text}
          />
        </div>
      )}
    </>
  )
}
