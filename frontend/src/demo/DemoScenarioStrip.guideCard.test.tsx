import { afterEach, describe, expect, it } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { Project } from '@/types'
import { DemoScenarioProvider } from './DemoScenarioProvider'
import { DemoScenarioStrip } from './DemoScenarioStrip'
import { holdGuideCardOpen } from './guideCardOpen'
import { buildChapterSteps, initialScenarioState, writeScenarioState } from './scenarioModel'
import { liveLoopState } from './scenarioTestState'

const SLUG = 'acme'
const RUN_SCAN_STEP = buildChapterSteps(SLUG, 'live-loop', initialScenarioState())[0]!

function demoProject(): Project {
  return {
    id: 'p-1',
    name: 'Demo',
    slug: SLUG,
    is_demo: true,
    generation_status: 'ready',
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
  } as Project
}

function renderStrip() {
  writeScenarioState(SLUG, liveLoopState('live-loop/run-scan', { engaged: true }))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/p/${SLUG}/events`]}>
        <DemoScenarioProvider project={demoProject()} pollIntervalMs={10_000}>
          <DemoScenarioStrip />
        </DemoScenarioProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  window.localStorage.clear()
})

describe('DemoScenarioStrip — beside an open guide card', () => {
  // The guide card is the one place the step's instruction is written; the
  // strip keeps to chapter, progress and step title, card open or not.
  it("names the step but leaves the instruction to the guide card", () => {
    renderStrip()
    expect(screen.getByText(RUN_SCAN_STEP.title)).toBeInTheDocument()
    expect(screen.queryByText(RUN_SCAN_STEP.instruction)).not.toBeInTheDocument()

    let release = () => {}
    act(() => {
      release = holdGuideCardOpen()
    })
    expect(screen.getByText(RUN_SCAN_STEP.title)).toBeInTheDocument()
    expect(screen.queryByText(RUN_SCAN_STEP.instruction)).not.toBeInTheDocument()
    act(() => release())
  })
})
