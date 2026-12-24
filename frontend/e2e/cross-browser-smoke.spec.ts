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
  const slug = /\/p\/([a-z0-9-]+)\//.exec(page.url())?.[1]
  expect(slug, page.url()).toBeTruthy()

  for (const route of ['overview', 'events', 'alerting']) {
    await page.goto(`/p/${slug}/${route}`)
    await expect(page.locator('main').first()).toBeVisible({ timeout: 60_000 })
    const overflow = await page.locator('html').evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      innerWidth: el.ownerDocument.defaultView?.innerWidth ?? el.clientWidth,
    }))
    expect(
      overflow.scrollWidth,
      `horizontal overflow on /p/${slug}/${route}: ${overflow.scrollWidth} > ${overflow.innerWidth}`,
    ).toBeLessThanOrEqual(overflow.innerWidth + 1)
  }

  const width = page.viewportSize()?.width ?? 1280
  if (width < 768) {
    await page.getByRole('button', { name: 'Open navigation' }).click()
    const closeDrawer = page.getByRole('button', { name: 'Close navigation' })
    await expect(closeDrawer).toBeVisible()
    await closeDrawer.click()
    await expect(closeDrawer).toBeHidden()
  }
})
