import { Activity, ClipboardList, ShieldCheck } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'

export type PillarId = 'plan' | 'observe' | 'govern'

/**
 * The three jobs tripl is built around — Plan → Observe → Govern — named once.
 *
 * The welcome hero and the Concepts page each wrote their own description of
 * the same three pillars, and the two had already drifted apart: the hero said
 * anomaly detection needed "Nothing to configure" while Concepts explained the
 * scans and monitors that have to be set up. Both now take the names,
 * taglines and icons from here. Lives apart from any component so tests can
 * import it without tripping react-refresh's components-only rule.
 */
export const PRODUCT_PILLARS: Readonly<
  Record<PillarId, { label: string; tagline: string; icon: LucideIcon }>
> = {
  plan: { label: 'Plan', tagline: 'what should happen', icon: ClipboardList },
  observe: { label: 'Observe', tagline: 'what actually happens', icon: Activity },
  govern: { label: 'Govern', tagline: 'keep plan & reality in sync', icon: ShieldCheck },
}

/**
 * The product's one-line story, told the same way on the sign-in page and the
 * welcome screen.
 */
export const PRODUCT_STORY = {
  eyebrow: 'Tracking plan operations',
  headline: 'Your tracking plan, checked against your warehouse.',
  /** The one pitch paragraph, for the sign-in page. */
  pitch:
    'Write down what you intend to track, check it against what your apps actually send, and hear about it the moment the numbers look wrong.',
  /** The same, for the public demo. */
  demoPitch:
    'Walk a ready-made workspace — a tracking plan, live scans, anomalies and alerts on a synthetic warehouse — with a guide that shows you where to click.',
} as const

/** Product pillars shown on the empty-workspace welcome hero. */
export const WELCOME_PILLARS: ReadonlyArray<{
  id: PillarId
  icon: LucideIcon
  eyebrow: string
  title: string
  description: string
}> = [
  {
    id: 'plan',
    icon: PRODUCT_PILLARS.plan.icon,
    eyebrow: PRODUCT_PILLARS.plan.label,
    title: 'Design what should be tracked',
    description:
      'A searchable tracking plan of every event, its fields, and typed properties. Changes happen on branches that are reviewed and merged like pull requests, so the live plan is never broken by accident.',
  },
  {
    id: 'observe',
    icon: PRODUCT_PILLARS.observe.icon,
    eyebrow: PRODUCT_PILLARS.observe.label,
    title: 'Watch the real data',
    // Not "Nothing to configure": signals need a Catalog + monitoring scan,
    // and notifications need an alert rule. Metrics are not part of the pitch.
    description:
      "Scans read your warehouse, and a monitoring scan learns each event's normal rhythm — flagging spikes, drops, and schema drift. Alert rules decide who hears about it.",
  },
  {
    id: 'govern',
    icon: PRODUCT_PILLARS.govern.icon,
    eyebrow: PRODUCT_PILLARS.govern.label,
    title: 'Stay in control',
    description:
      'Reconciliation shows the missing events (in the plan, no longer arriving) and the undocumented ones (arriving, not in the plan). Coverage, an audit log, roles, and scoped API keys keep the plan honest.',
  },
]
