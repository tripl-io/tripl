import { randomUUID } from 'node:crypto'

import { assertNoAxeViolations } from './axe'
import { expect, test } from './fixtures'

test('auth screen has no WCAG 2A/2AA axe violations', async ({ page }) => {
  await page.goto('/auth')
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible({
    timeout: 60_000,
  })
  await assertNoAxeViolations(page, '/auth')
})

test('workspace and core project routes have no WCAG 2A/2AA axe violations', async ({
  page,
  account,
}) => {
  expect(account.email).toBeTruthy()
  const slug = `e2e-axe-${randomUUID().slice(0, 8)}`
  const created = await page.request.post('/api/v1/projects', {
    data: { name: 'Accessibility e2e', slug },
  })
  expect(created.status(), await created.text()).toBe(201)

  const routes = [
    '/workspace',
    `/p/${slug}/overview`,
    `/p/${slug}/events`,
    `/p/${slug}/alerting`,
  ]
  for (const route of routes) {
    await page.goto(route)
    await expect(page.locator('main').first()).toBeVisible({ timeout: 60_000 })
    await assertNoAxeViolations(page, route)
  }
})
