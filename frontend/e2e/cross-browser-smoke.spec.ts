import { randomUUID } from 'node:crypto'

import { expect, test } from './fixtures'

/**
 * Cross-browser (Chromium, WebKit/Desktop Safari) and mobile (Pixel 7) smoke:
 * creates a project via the Radix dialog, walks core routes checking for
 * horizontal overflow, and verifies the mobile navigation drawer when narrow.
 */
test('creates a project, renders core routes without horizontal overflow, and opens the mobile drawer', async ({
  page,
  account,
}) => {
  expect(account.email).toBeTruthy()

  await page.goto('/workspace?new=1')
  const dialog = page.getByRole('dialog', { name: 'New project' })
  await expect(dialog).toBeVisible({ timeout: 60_000 })
  await dialog.getByLabel('Project name').fill(`Cross ${randomUUID().slice(0, 6)}`)
  await dialog.getByRole('button', { name: 'Create', exact: true }).click()
  await page.waitForURL(/\/o\/[^/]+\/p\/[a-z0-9-]+\/overview$/, { timeout: 60_000 })
  const projectBase = /(\/o\/[^/]+\/p\/[a-z0-9-]+)\/overview$/.exec(
    new URL(page.url()).pathname,
  )?.[1]
  expect(projectBase, page.url()).toBeTruthy()

  const width = page.viewportSize()?.width ?? 1280
  const isDrawerNav = width < 1024
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  const nav = page.getByRole('navigation', { name: 'Main navigation' })

  const assertNoHorizontalOverflow = async (route: string, heading: string) => {
    const main = page.locator('main').first()
    await expect(main).toBeVisible({ timeout: 60_000 })
    await expect(main.getByRole('heading', { level: 1, name: heading, exact: true })).toBeVisible({
      timeout: 60_000,
    })
    const overflow = await page.locator('html').evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      innerWidth: el.ownerDocument.defaultView?.innerWidth ?? el.clientWidth,
    }))
    expect(
      overflow.scrollWidth,
      `horizontal overflow on ${projectBase}/${route}: ${overflow.scrollWidth} > ${overflow.innerWidth}`,
    ).toBeLessThanOrEqual(overflow.innerWidth + 1)
  }

  // Already on `${projectBase}/overview` after project creation — navigate
  // between project surfaces via SPA links instead of full-document `page.goto`
  // reloads, which tear down in-flight background fetches in WebKit.
  await assertNoHorizontalOverflow('overview', 'Home')

  for (const [route, heading] of [
    ['events', 'Events'],
    ['alerting', 'Alerts'],
  ] as const) {
    if (isDrawerNav) {
      await expect(openNav).toHaveAttribute('aria-expanded', 'false')
      await openNav.click()
      await expect(openNav).toHaveAttribute('aria-expanded', 'true')
    }
    await nav.locator(`a[href="${projectBase}/${route}"]`).click()
    await page.waitForURL(
      (url) => url.pathname === `${projectBase}/${route}`,
      { timeout: 60_000 },
    )
    await assertNoHorizontalOverflow(route, heading)
  }

  if (isDrawerNav) {
    await expect(openNav).toHaveAttribute('aria-expanded', 'false')
    await openNav.click()
    const closeDrawer = nav.getByRole('button', { name: 'Close navigation' })
    await expect(closeDrawer).toBeVisible()
    await closeDrawer.click()
    await expect(openNav).toHaveAttribute('aria-expanded', 'false')
    await expect(page.locator('#app-sidebar')).toHaveAttribute('inert', '')
  }
})
