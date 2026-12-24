import { CoachBeacon, type CoachAlign, type CoachSide } from './CoachBeacon'
import { DemoGuide } from './DemoGuide'

export interface ScenarioCoachOverlayProps {
  showBeacon: boolean
  showGuide: boolean
  anchorEl: HTMLElement
  tag?: string
  side?: CoachSide
  align?: CoachAlign
  ringed: boolean
  onCoveredChange: (covered: boolean) => void
  stepKey: string
  position: number
  total: number
  chapter?: string
  title: string
  instruction: string
  instructionId: string
  cue?: string
  onMute: () => void
}

/**
 * The visible chrome of a coach mark (beacon ring + corner guide), split into
 * its own lazy chunk so non-demo product pages that wrap controls in
 * `ScenarioCoachMark` never download `CoachBeacon`, `DemoGuide`, or
 * `guidePlacement`.
 */
export default function ScenarioCoachOverlay({
  showBeacon,
  showGuide,
  anchorEl,
  tag,
  side,
  align,
  ringed,
  onCoveredChange,
  stepKey,
  position,
  total,
  chapter,
  title,
  instruction,
  instructionId,
  cue,
  onMute,
}: ScenarioCoachOverlayProps) {
  return (
    <>
      {showBeacon && (
        <CoachBeacon
          anchor={anchorEl}
          tag={tag}
          side={side}
          align={align}
          ring={ringed}
          onCoveredChange={onCoveredChange}
        />
      )}
      {showGuide && (
        <DemoGuide
          // Folding is a choice about one step: the next one opens unfolded.
          key={stepKey}
          stepKey={stepKey}
          position={position}
          total={total}
          chapter={chapter}
          title={title}
          instruction={instruction}
          instructionId={instructionId}
          cue={cue}
          avoid={anchorEl}
          onMute={onMute}
        />
      )}
    </>
  )
}
