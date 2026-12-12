import { demoTest, expect } from './fixtures'

/**
 * "Compare with saved" on a saved SQL metric (issue #499): the metric editor
 * dry-runs the saved query and the edited one over the same data source,
 * interval and window, and shows both totals and the change, without saving.
 *
 * The saved side runs for real: the demo's own SQL metric against the demo
 * warehouse. The demo's in-memory warehouse only answers that one statement,
 * so the edited (filtered) query's preview is answered here, from the real
 * saved series scaled by half: the comparison must then read -50%.
 */
demoTest('editing a saved SQL metric filter compares it with the saved query and saves nothing', async ({
  page,
  demo: slug,
}) => {
  const list = await page.request.get(`/api/v1/projects/${slug}/metrics?kind=sql`)
  expect(list.status(), await list.text()).toBe(200)
  const metric = ((await list.json()).items as { id: string; name: string }[]).find(
    (m) => m.name === 'active_sessions',
  )
  expect(metric, 'the demo has its active_sessions SQL metric').toBeTruthy()
  const metricUrl = `/api/v1/projects/${slug}/metrics/${metric!.id}`
  const savedBefore = await (await page.request.get(metricUrl)).json()

  const writes: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/v1/') && request.method() !== 'GET' && !request.url().endsWith('/metrics/preview')) {
      writes.push(`${request.method()} ${request.url()}`)
    }
  })
  const previews: { sql: string; interval: string; data_source_id: string }[] = []
  await page.route('**/api/v1/**/metrics/preview', async (route) => {
    const body = route.request().postDataJSON() as { sql: string; interval: string; data_source_id: string }
    previews.push(body)
    if (!/\bWHERE\b/i.test(body.sql)) return route.continue()
    // The edited query: the saved series, halved (the filter keeps half the rows).
    const real = await route.fetch({ postData: { ...body, sql: savedSql } })
    const result = await real.json()
    const points = (result.points as { bucket: string; value: number }[]).map((p) => ({
      ...p,
      value: p.value / 2,
    }))
    return route.fulfill({ response: real, json: { ...result, points } })
  })
  let savedSql = ''

  await page.goto(`/p/${slug}/metrics/${metric!.id}/edit`)
  const editor = page.getByLabel('Metric SQL')
  await expect(editor).toBeVisible({ timeout: 60_000 })
  savedSql = ((await editor.textContent()) ?? '').replace(/\s+/g, ' ').trim()
  expect(savedSql).toContain('FROM events')

  // Edit the query: add a filter before the GROUP BY.
  await editor.click()
  await page.keyboard.press('ControlOrMeta+a')
  await page.keyboard.insertText(savedSql.replace('GROUP BY', "WHERE event_name <> 'Paywall View' GROUP BY"))

  await page.getByRole('button', { name: 'Compare with saved' }).click()

  const summary = page.getByRole('status').filter({ hasText: 'buckets compared' })
  await expect(summary).toBeVisible({ timeout: 60_000 })
  await expect(summary).toContainText(/saved .* · draft .* · change .*\(-50(\.0)?%\)/)
  await expect(summary).toContainText('A change of — means it is undefined')

  // Both sides ran over the same source and interval: the saved text, then the edit.
  expect(previews).toHaveLength(2)
  expect(previews[0]!.data_source_id).toBe(previews[1]!.data_source_id)
  expect(previews[0]!.interval).toBe(previews[1]!.interval)
  expect(previews.map((p) => /\bWHERE\b/i.test(p.sql)).sort()).toEqual([false, true])

  // Comparing saved nothing: no write request, and the stored metric is as it was.
  expect(writes).toEqual([])
  expect(await (await page.request.get(metricUrl)).json()).toEqual(savedBefore)
})
