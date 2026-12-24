import { demoTest, expect, waitForDemoHistory } from './fixtures'

demoTest('an incident captures a reproducible assertion on its note draft', async ({ page, demo }) => {
  await waitForDemoHistory(page, demo)
  const inboxUrl = `/api/v1/projects/${demo}/alert-inbox`
  let listed: { correlation_group_id: string; note: string | null } | undefined
  let groupId = ''
  let noteSaved = false
  // A deterministic event-scoped incident while preserving the demo's real page and permissions.
  // Only the scope is made up: the note is saved to and read back from the server.
  await page.route(url => url.pathname.endsWith(`/projects/${demo}/alert-inbox`), async route => {
    const response = await route.fetch()
    const body = await response.json()
    if (!listed) {
      expect(body.items.length).toBeGreaterThan(0)
      listed = body.items[0]
      groupId = body.items[0].correlation_group_id
    }
    // By id: a later listing may put another incident first.
    const note = noteSaved
      ? (await (await page.request.get(`${inboxUrl}/${groupId}`)).json()).note
      : 'Initial investigation'
    const group = { ...listed, scope_type: 'event', scope_types: ['event'],
      scope_names: ['purchase'], note }
    await route.fulfill({ response, json: { ...body, items: [group], total: 1, next_cursor: null } })
  })
  await page.goto(`/p/${demo}/alerting?section=inbox`)
  await page.getByText('Reproduce tracking regression', { exact: true }).click({ timeout: 60_000 })
  await expect(page.getByLabel('Tracked event')).toHaveValue('purchase')
  await page.getByLabel('healthy artifact page').fill('https://ci.example/artifacts/healthy')
  await page.getByLabel('suspect artifact page').fill('https://ci.example/artifacts/suspect')
  await page.getByLabel('CLI report JSON').fill(JSON.stringify({
    version: 1, event: 'purchase', journey: 'checkout', fixture: 'order1', verdict: 'reproduced',
    healthy: { build: 'build1', count: 1 }, suspect: { build: 'build2', count: 0 }, candidate: null,
  }))
  await page.getByRole('button', { name: 'Add evidence to note draft' }).click()
  const draft = page.getByPlaceholder('Replace the note…')
  await expect(draft).toHaveValue(/Initial investigation[\s\S]*Reproduction: reproduced/)
  await expect(draft).toHaveValue(/tripl reproduce/)
  // The whole draft, so a note the server cuts short anywhere cannot pass.
  const typed = await draft.inputValue()
  // By the end of the path: the page addresses the project inside its organization.
  // Bounded: with no limit of its own, a save this never sees fails only when the whole test times out.
  const saving = page.waitForResponse(
    response => new URL(response.url()).pathname.endsWith(`/projects/${demo}/alert-inbox/${groupId}/actions`),
    { timeout: 30_000 },
  )
  await page.getByRole('button', { name: 'Save note' }).click()
  const saved = await saving
  expect(saved.status(), await saved.text()).toBe(200)
  noteSaved = true
  const stored = await (await page.request.get(`${inboxUrl}/${groupId}`)).json()
  expect(stored.note).toBe(typed.trim())
  await page.reload()
  await expect(page.locator('p').filter({ hasText: /Initial investigation.*Reproduction: reproduced/s }))
    .toBeVisible({ timeout: 60_000 })

  // The demo is shared with other specs: put the note back.
  const restored = await page.request.post(`${inboxUrl}/${groupId}/actions`, {
    data: { action: 'note', note: listed?.note ?? '' },
  })
  expect(restored.status(), await restored.text()).toBe(200)
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})
