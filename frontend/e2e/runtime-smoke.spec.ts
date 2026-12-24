import { randomUUID } from 'node:crypto'

import { expect, test } from './fixtures'

/**
 * Smoke test built for the production single-container `runtime` image
 * (FastAPI serving both `/api/v1` and the compiled SPA under `dist/`):
 * verifies form sign-up + cookie persistence across reload, project creation,
 * direct deep-links to lazy-loaded routes, CSP header, non-immutable 404s on
 * missing assets, and zero console/page/asset errors.
 */
test('serves the production SPA, keeps sessions across reload, and loads lazy routes cleanly', async ({
  page,
}) => {
  const consoleErrors: string[] = []
  const pageErrors: string[] = []
  const failedAssets: string[] = []
  const unexpectedAuthErrors: string[] = []
  let authenticated = false

  const onConsole = (message: { type: () => string; text: () => string }) => {
    if (message.type() !== 'error') return
    const text = message.text()
    // Visiting /auth before signing up triggers the expected unauthenticated
    // GET /api/v1/auth/me probe, which Chromium logs as a 401 console error.
    if (!authenticated && /status of 401\b/.test(text)) return
    consoleErrors.push(text)
  }
  const onPageError = (error: Error) => {
    pageErrors.push(error.stack || error.message || String(error))
  }
  const onResponse = (response: { url: () => string; status: () => number }) => {
    const pathname = new URL(response.url()).pathname
    if (pathname.startsWith('/assets/') && response.status() >= 400) {
      failedAssets.push(`${response.status()} ${pathname}`)
    }
    if (
      pathname.startsWith('/api/v1/') &&
      response.status() === 401 &&
      (authenticated || !pathname.endsWith('/api/v1/auth/me'))
    ) {
      unexpectedAuthErrors.push(`401 ${pathname}`)
    }
  }

  page.on('console', onConsole)
  page.on('pageerror', onPageError)
  page.on('response', onResponse)

  try {
    const email = `e2e-runtime-${randomUUID().slice(0, 8)}@example.com`
    const password = `E2e-${randomUUID()}`

    await page.goto('/auth')
    await page.getByRole('tab', { name: 'Create account' }).click()
    await page.getByLabel('Name').fill('Runtime Smoke')
    await page.getByLabel('Email').fill(email)
    await page.getByLabel('Password', { exact: true }).fill(password)
    await page.getByRole('button', { name: 'Create your account' }).click()

    await expect(page.getByRole('button', { name: /^Account menu/ }).first()).toBeVisible({
      timeout: 60_000,
    })
    authenticated = true

    // Confirm the Secure session cookie survives a full reload over http://localhost.
    await page.reload()
    await expect(page.getByRole('button', { name: /^Account menu/ }).first()).toBeVisible({
      timeout: 60_000,
    })

    await page.goto('/workspace?new=1')
    const dialog = page.getByRole('dialog', { name: 'New project' })
    await expect(dialog).toBeVisible({ timeout: 60_000 })
    await dialog.getByLabel('Project name').fill(`Runtime ${randomUUID().slice(0, 6)}`)
    await dialog.getByRole('button', { name: 'Create', exact: true }).click()
    await page.waitForURL(/\/p\/[a-z0-9-]+\/overview$/, { timeout: 60_000 })
    const projectBase = /((?:\/o\/[^/]+)?\/p\/[a-z0-9-]+)\/overview$/.exec(
      new URL(page.url()).pathname,
    )?.[1]
    expect(projectBase, page.url()).toBeTruthy()

    for (const route of ['events', 'metrics', 'alerting', 'scans', 'branches']) {
      await page.goto(`${projectBase}/${route}`)
      await expect(page.locator('main').first()).toBeVisible({ timeout: 60_000 })
    }

    if (process.env.E2E_RUNTIME_SMOKE === '1') {
      const rootResp = await page.request.get('/')
      expect(rootResp.status()).toBe(200)
      expect(rootResp.headers()['content-security-policy']).toBeTruthy()

      const missingAsset = await page.request.get('/assets/does-not-exist-runtime-smoke.js')
      expect(missingAsset.status()).toBe(404)
      expect(missingAsset.headers()['cache-control'] ?? '').not.toContain('immutable')
    }

    expect(unexpectedAuthErrors, 'Unexpected 401 response(s)').toEqual([])
    expect(failedAssets, 'Failed /assets/* responses').toEqual([])
    expect(pageErrors, 'Uncaught pageerror(s)').toEqual([])
    expect(consoleErrors, 'Console error(s)').toEqual([])
  } finally {
    page.off('console', onConsole)
    page.off('pageerror', onPageError)
    page.off('response', onResponse)
  }
})
