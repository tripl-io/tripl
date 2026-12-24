/**
 * What an open edit of a stored metric keeps, and what it takes from the
 * server, while the author moves between metric kinds.
 */

import { mergeList, rebaseDraft, type RebaseOptions } from '@/lib/draftRebase'
import type { MetricDefinitionDetailResponse, MetricKind } from '@/types'
import { DEFINITION_FIELDS, savedDimensions, type MetricDraft } from './metricDraft'

type KindDimensions = Pick<MetricDraft, 'breakdownColumns' | 'appVersionColumn' | 'platformColumn'>

/** Dimension columns set aside when the author left a kind, and the stored metric as it stood then. */
export interface SetAsideKind {
  dimensions: KindDimensions
  base: MetricDraft
}

/**
 * How an open edit takes in a newer version of the metric. Breakdowns are a
 * list, so both sides' additions and removals survive.
 */
export const REBASE_OPTIONS: RebaseOptions<MetricDraft> = {
  units: [DEFINITION_FIELDS],
  merge: { breakdownColumns: mergeList },
}

/**
 * While the draft is of another kind than the stored metric, its dimension
 * columns belong to another source: nothing of the server's may be mixed in.
 */
const keepDraft = <V,>(draft: V): V => draft
export const REBASE_OPTIONS_OTHER_KIND: RebaseOptions<MetricDraft> = {
  units: [DEFINITION_FIELDS],
  merge: { breakdownColumns: keepDraft, appVersionColumn: keepDraft, platformColumn: keepDraft },
}

/** The inputs each kind is defined by. */
const KIND_FIELDS: Record<MetricKind, readonly (keyof MetricDraft)[]> = {
  sql: ['dataSourceId', 'interval', 'metricSql', 'sqlTimeColumn', 'sqlValueColumn'],
  fact: ['interval', 'factComposition', 'numeratorOp', 'denominatorOp'],
  event_composition: [
    'composition',
    'userIdColumn',
    'numeratorEventId',
    'denominatorEventId',
    'numeratorEventTypeId',
    'denominatorEventTypeId',
  ],
}

/**
 * `draft` switched to `next`. The kind gets back the dimension columns it had
 * earlier in this session, else what was saved for it. While the draft was of
 * another kind, a refetch could not update the stored kind's inputs, so coming
 * back to it takes in what the server changed since (`base` is its latest).
 */
export function switchKind(
  draft: MetricDraft,
  next: MetricKind,
  setAside: SetAsideKind | undefined,
  metric: MetricDefinitionDetailResponse | null,
  base: MetricDraft,
): MetricDraft {
  const switched = {
    ...draft,
    kind: next,
    ...(setAside?.dimensions ?? savedDimensions(metric, next)),
  }
  if (!setAside || base.kind !== next || !metric) return switched
  // A metric stored as another kind back then had no columns saved for this one.
  const from =
    setAside.base.kind === next ? setAside.base : { ...setAside.base, ...savedDimensions(null, next) }
  return {
    ...rebaseDraft(switched, from, base, {
      units: [KIND_FIELDS[next]],
      merge: { breakdownColumns: mergeList },
    }),
    kind: next,
  }
}
