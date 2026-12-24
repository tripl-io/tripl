import { Suspense, type ReactNode } from 'react'

import { SectionSkeleton } from '@/components/states'

import { SECTION_SKELETON, type AlertingSection } from './sections'

export function SectionFallback({ section }: { section: AlertingSection }) {
  const { variant, label } = SECTION_SKELETON[section]
  return <SectionSkeleton variant={variant} label={label} />
}

/**
 * Inside the tabpanel, not around it: the selected tab's `aria-controls` must
 * name a panel that exists while the section's chunk is still on its way. The
 * page header and the tab strip stay outside it, so the title never waits for
 * a chunk (#237 rule 1).
 */
export function SectionSuspense({ section, children }: { section: AlertingSection; children: ReactNode }) {
  return (
    <Suspense fallback={<SectionFallback section={section} />}>
      {children}
    </Suspense>
  )
}
