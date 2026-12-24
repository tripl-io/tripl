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
  await page.waitForURL(/\/p\/[a-z0-9-]+\/overview$/, { timeout: 60_000 })
  const projectBase = /((?:\/o\/[^/]+)?\/p\/[a-z0-9-]+)\/overview$/.exec(
    new URL(page.url()).pathname,
  )?.[1]
  expect(projectBase, page.url()).toBeTruthy()

  for (const route of ['overview', 'events', 'alerting']) {
    await page.goto(`${projectBase}/${route}`)
    await expect(page.locator('main').first()).toBeVisible({ timeout: 60_000 })
    const overflow = await page.locator('html').evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      innerWidth: el.ownerDocument.defaultView?.innerWidth ?? el.clientWidth,
    }))
    expect(
      overflow.scrollWidth,
      `horizontal overflow on ${projectBase}/${route}: ${overflow.scrollWidth} > ${overflow.innerWidth}`,
    ).toBeLessThanOrEqual(overflow.innerWidth + 1)
  }

  const width = page.viewportSize()?.width ?? 1280
  if (width < 768) {
    const openNav = page.getByRole('button', { name: 'Open navigation' })
    await expect(openNav).toHaveAttribute('aria-expanded', 'false')
    await openNav.click()
    const closeDrawer = page
      .getByRole('navigation', { name: 'Main navigation' })
      .getByRole('button', { name: 'Close navigation' })
    await expect(closeDrawer).toBeVisible()
    await closeDrawer.click()
    await expect(openNav).toHaveAttribute('aria-expanded', 'false')
    await expect(page.locator('#app-sidebar')).toHaveAttribute('inert', '')
  }
})
