import { demoTest, expect } from './fixtures'

interface PlannedEventRow {
  id: string
  label: string
  scope_type: string | null
  scope_ref: string | null
}

/**
 * Expected windows (F18, #271; planned events in the API), on the demo: its
 * seeded promo sits on a catalog metric, so that metric's chart shades the
 * window and lists it; a window added from the card shows up there and can be
 * deleted again.
 */
demoTest('the demo promo shades its metric chart, and an expected window can be added and removed', async ({
  page,
  demo: slug,
}) => {
  const projectBase = `/p/${slug}`

  // The seeded promo, and the catalog metric it covers.
  const resp = await page.request.get(`/api/v1/projects/${slug}/planned-events`)
  expect(resp.status(), await resp.text()).toBe(200)
  const seeded = ((await resp.json()) as PlannedEventRow[]).find(row => row.label === 'Spring promo (planned)')
  expect(seeded?.scope_type).toBe('metric')
  const metricId = seeded!.scope_ref!

  await page.goto(`${projectBase}/monitoring/metric/${metricId}`)
  const card = page.locator('#planned-events')
  // A route's first visit compiles it on the dev server: give it time.
  await expect(card.getByRole('heading', { name: 'Expected windows' })).toBeVisible({ timeout: 60_000 })
  await expect(card.getByText('Spring promo (planned)')).toBeVisible()
  // The chart names the shaded window for screen readers.
  await expect(page.getByTestId('planned-window').first()).toContainText('Spring promo (planned)')

  // The form sits behind a button until asked for.
  await card.getByRole('button', { name: 'New expected window' }).click()
  // Add one from the card (default window: now to a day from now)...
  await card.getByLabel('Expected window label').fill('E2E launch')
  await card.getByRole('button', { name: 'Create expected window' }).click()
  await expect(card.getByText('E2E launch')).toBeVisible()

  // ...and delete it again.
  await card.getByRole('button', { name: 'Actions for E2E launch' }).click()
  await page.getByRole('menuitem', { name: 'Delete' }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: 'Delete' }).click()
  await expect(card.getByText('E2E launch')).toHaveCount(0)
  await expect(card.getByText('Spring promo (planned)')).toBeVisible()
})
