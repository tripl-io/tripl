import { rmSync } from 'node:fs'
import { request, type FullConfig } from '@playwright/test'

export default async function globalTeardown(config: FullConfig): Promise<void> {
  const slug = process.env.E2E_SHARED_DEMO_SLUG
  const statePath = process.env.E2E_SHARED_DEMO_STATE
  if (!slug || !statePath) return

  const baseURL = config.projects[0]?.use.baseURL
  const context = await request.newContext({ baseURL, storageState: statePath })
  try {
    await context.delete(`/api/v1/projects/demo/${slug}`)
  } finally {
    await context.dispose()
    rmSync(statePath, { force: true })
  }
}
