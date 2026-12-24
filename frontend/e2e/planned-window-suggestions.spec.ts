import { demoTest, expect, waitForDemoHistory } from './fixtures'

interface PlannedEventRow {
  id: string
}

/**
 * Suggested recurring windows (#271): the demo's weekly promo was marked
 * expected three weeks running, so the Expected windows page suggests planning its
 * next sends; planning them creates the windows and retires the suggestion.
 */
demoTest('a suggested recurring window is planned from the annotations page', async ({
  page,
  demo: slug,
}) => {
  // The three expected sends span three weeks: the history fill's.
  await waitForDemoHistory(page, slug)

  const beforeResp = await page.request.get(`/api/v1/projects/${slug}/planned-events`)
  expect(beforeResp.status(), await beforeResp.text()).toBe(200)
  const beforeIds = new Set(((await beforeResp.json()) as PlannedEventRow[]).map((row) => row.id))

  try {
    await page.goto(`/p/${slug}/annotations`)
    // A route's first visit compiles it on the dev server: give it time.
    const suggestions = page.getByTestId('planned-window-suggestions')
    const promo = suggestions.getByRole('listitem').filter({ hasText: 'Weekly promo email' })
    await expect(promo).toBeVisible({ timeout: 60_000 })
    await expect(promo.getByText('Paywall View')).toBeVisible()

    await promo.getByRole('button', { name: /^Plan the next 4 windows on Paywall View$/ }).click()
    await expect(page.getByText('Planned the next 4 windows')).toBeVisible()
    await expect(suggestions).toHaveCount(0)
    await expect(page.getByTestId('planned-events-list').getByText('Weekly promo email')).toHaveCount(4)
  } finally {
    const afterResp = await page.request.get(`/api/v1/projects/${slug}/planned-events`)
    if (afterResp.ok()) {
      const rows = (await afterResp.json()) as PlannedEventRow[]
      for (const row of rows) {
        if (!beforeIds.has(row.id)) {
          await page.request.delete(`/api/v1/projects/${slug}/planned-events/${row.id}`)
        }
      }
    }
  }
})
