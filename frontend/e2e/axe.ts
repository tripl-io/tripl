import { createRequire } from 'node:module'
import type { Page } from '@playwright/test'

interface AxeNode {
  target: string[]
  failureSummary?: string
}

interface AxeViolation {
  id: string
  impact?: string | null
  help: string
  nodes: AxeNode[]
}

interface AxeResults {
  violations: AxeViolation[]
}

interface AxeApi {
  run: (
    context: unknown,
    options: { runOnly: { type: 'tag'; values: string[] } },
  ) => Promise<AxeResults>
}

const require = createRequire(import.meta.url)
const AXE_SCRIPT_PATH = require.resolve('axe-core/axe.min.js')

export async function assertNoAxeViolations(page: Page, label: string): Promise<void> {
  await page.addScriptTag({ path: AXE_SCRIPT_PATH })
  const results = await page.evaluate(async (): Promise<AxeResults> => {
    const scope = globalThis as unknown as { axe: AxeApi; document: unknown }
    return scope.axe.run(scope.document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa'] } })
  })

  if (results.violations.length === 0) return
  const formatted = results.violations
    .map((violation) => {
      const impact = violation.impact ?? 'unknown'
      const nodes = violation.nodes
        .slice(0, 3)
        .map((node) => {
          const target = node.target.join(' ')
          const summary = (node.failureSummary ?? '').replace(/\s+/g, ' ').trim()
          return `    - ${target}${summary ? `: ${summary}` : ''}`
        })
        .join('\n')
      return `  [${impact}] ${violation.id}: ${violation.help}\n${nodes}`
    })
    .join('\n')
  throw new Error(
    `axe-core found ${results.violations.length} WCAG 2A/2AA violation(s) on ${label}:\n${formatted}`,
  )
}
