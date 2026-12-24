import { randomUUID } from 'node:crypto'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { request, type FullConfig } from '@playwright/test'

// Mirrors DEMO_BUILD_TIMEOUT_MS in ./fixtures without loading test fixtures here.
const DEMO_BUILD_TIMEOUT_MS = 320_000

/**
 * Start the shared demo once per run (when E2E_PREBUILD_DEMO=1) so the worker
 * fills its history in the background while unrelated specs run, and a worker
 * restart after a failure does not trigger a second demo build.
 */
async function prebuildSharedDemo(baseURL: string | undefined): Promise<void> {
  if (process.env.E2E_PREBUILD_DEMO !== '1') return
  if (process.env.E2E_SHARED_DEMO_SLUG && process.env.E2E_SHARED_DEMO_STATE) return

  const demoContext = await request.newContext({ baseURL })
  try {
    const email = `e2e-shared-demo-${randomUUID().slice(0, 8)}@example.com`
    const password = `E2e-${randomUUID()}`
    const registerResp = await demoContext.post('/api/v1/auth/register', {
      data: { email, password, name: 'E2E Shared Demo' },
    })
    if (registerResp.status() !== 201) {
      throw new Error(
        `could not sign up the shared demo account: ${registerResp.status()} ${await registerResp.text()}`,
      )
    }

    const createResp = await demoContext.post('/api/v1/projects/demo')
    if (createResp.status() !== 202) {
      throw new Error(
        `could not start the shared demo build: ${createResp.status()} ${await createResp.text()}`,
      )
    }
    const { slug } = (await createResp.json()) as { slug: string }

    const deadline = Date.now() + DEMO_BUILD_TIMEOUT_MS
    let lastStatus = 'seeding'
    while (Date.now() < deadline) {
      const statusResp = await demoContext.get(`/api/v1/projects/${slug}`)
      const statusCode = statusResp.status()
      if (statusCode === 200) {
        const project = (await statusResp.json()) as { generation_status?: string | null }
        lastStatus = project.generation_status ?? 'unknown'
        if (lastStatus === 'ready') {
          const statePath = join(tmpdir(), `tripl-e2e-shared-demo-${slug}.json`)
          await demoContext.storageState({ path: statePath })
          process.env.E2E_SHARED_DEMO_SLUG = slug
          process.env.E2E_SHARED_DEMO_STATE = statePath
          return
        }
        if (lastStatus === 'failed') {
          throw new Error(`shared demo ${slug} generation failed`)
        }
      } else if (statusCode !== 404) {
        throw new Error(
          `unexpected status polling shared demo ${slug}: ${statusCode} ${await statusResp.text()}`,
        )
      }
      await new Promise<void>((resolve) => {
        setTimeout(resolve, 2_000)
      })
    }
    throw new Error(`shared demo ${slug} was still ${lastStatus} after ${DEMO_BUILD_TIMEOUT_MS}ms`)
  } finally {
    await demoContext.dispose()
  }
}

/**
 * An organization owner for the tests that need one (organization settings),
 * and optionally the prebuilt shared demo (E2E_PREBUILD_DEMO=1).
 *
 * On a fresh instance the first account to sign up becomes its owner, so this
 * signs one up before any test runs — in CI the stack is brand new. Against a
 * stack that already has an owner, pass one in with E2E_OWNER_EMAIL and
 * E2E_OWNER_PASSWORD instead. The credentials reach the tests through the
 * environment, which Playwright hands from global setup to every worker.
 */
export default async function globalSetup(config: FullConfig): Promise<void> {
  const baseURL = config.projects[0]?.use.baseURL
  if (!process.env.E2E_OWNER_EMAIL || !process.env.E2E_OWNER_PASSWORD) {
    const context = await request.newContext({ baseURL })
    const email = `e2e-owner-${randomUUID().slice(0, 8)}@example.com`
    const password = `E2e-${randomUUID()}`
    const resp = await context.post('/api/v1/auth/register', {
      data: { email, password, name: 'E2E Owner' },
    })
    if (resp.status() !== 201) {
      throw new Error(`could not sign up the e2e owner: ${resp.status()} ${await resp.text()}`)
    }
    const me = (await resp.json()) as { role?: string | null }
    await context.dispose()
    if (me.role === 'owner') {
      process.env.E2E_OWNER_EMAIL = email
      process.env.E2E_OWNER_PASSWORD = password
    } else if (process.env.CI) {
      // CI brings up a fresh stack, so this account must be its first.
      throw new Error(`the e2e owner signed up as ${me.role ?? 'no role'}, not owner: is the stack fresh?`)
    }
  }
  await prebuildSharedDemo(baseURL)
}
