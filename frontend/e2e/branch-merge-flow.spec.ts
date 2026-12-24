import { randomUUID } from 'node:crypto'

import { expect, test } from './fixtures'

/**
 * Full UI merge journey on a real stack:
 * seed a branch with one added event -> open the branch page -> Submit for
 * review (handling the reviewer picker when other users exist) -> Approve ->
 * Merge to main -> confirm -> verify branch is merged and event is on main.
 */
test('submits, approves, and merges a branch through the UI', async ({ page, account }) => {
  expect(account.email).toBeTruthy()
  const slug = `e2e-merge-ui-${randomUUID().slice(0, 8)}`
  const project = await page.request.post('/api/v1/projects', {
    data: { name: 'Branch merge UI e2e', slug },
  })
  expect(project.status(), await project.text()).toBe(201)

  const eventType = await page.request.post(`/api/v1/projects/${slug}/event-types`, {
    data: { name: 'page_view', display_name: 'Page view' },
  })
  expect(eventType.status(), await eventType.text()).toBe(201)
  const mainTypeId = ((await eventType.json()) as { id: string }).id

  const homeEvent = await page.request.post(`/api/v1/projects/${slug}/events`, {
    data: { event_type_id: mainTypeId, name: 'home' },
  })
  expect(homeEvent.status(), await homeEvent.text()).toBe(201)

  const branch = await page.request.post(`/api/v1/projects/${slug}/branches`, {
    data: { name: 'feat-merge-ui' },
  })
  expect(branch.status(), await branch.text()).toBe(201)
  const branchId = ((await branch.json()) as { id: string }).id

  const branchTypesResp = await page.request.get(
    `/api/v1/projects/${slug}/event-types?branch=${branchId}`,
  )
  expect(branchTypesResp.status(), await branchTypesResp.text()).toBe(200)
  const branchType = ((await branchTypesResp.json()) as { id: string; name: string }[]).find(
    (item) => item.name === 'page_view',
  )
  expect(branchType).toBeDefined()

  const added = await page.request.post(`/api/v1/projects/${slug}/events?branch=${branchId}`, {
    data: { event_type_id: branchType!.id, name: 'checkout_done' },
  })
  expect(added.status(), await added.text()).toBe(201)

  await page.goto(`/p/${slug}/branches/${branchId}`)
  await expect(page.getByText('checkout_done', { exact: false }).first()).toBeVisible({
    timeout: 60_000,
  })
  await expect(page.getByRole('button', { name: 'Submit for review', exact: true })).toBeEnabled({
    timeout: 60_000,
  })

  await page.getByRole('button', { name: 'Submit for review', exact: true }).click()
  const submitWithoutReviewer = page.getByRole('button', {
    name: 'Submit without a reviewer',
    exact: true,
  })
  const approveButton = page.getByRole('button', { name: 'Approve', exact: true })
  await expect(submitWithoutReviewer.or(approveButton)).toBeVisible({ timeout: 30_000 })
  if (await submitWithoutReviewer.isVisible()) {
    await submitWithoutReviewer.click()
  }

  await expect(approveButton).toBeEnabled({ timeout: 60_000 })
  await approveButton.click()

  const mergeButton = page.getByRole('button', { name: 'Merge to main', exact: true })
  await expect(mergeButton).toBeEnabled({ timeout: 60_000 })
  await mergeButton.click()

  const confirmDialog = page.getByRole('alertdialog')
  await expect(confirmDialog).toBeVisible()
  const mergeResponse = page.waitForResponse(
    (response) =>
      response.request().method() === 'POST' &&
      new URL(response.url()).pathname.endsWith(`/projects/${slug}/branches/${branchId}/merge`),
    { timeout: 60_000 },
  )
  await confirmDialog.getByRole('button', { name: 'Merge', exact: true }).click()
  expect((await mergeResponse).status()).toBe(200)

  await expect
    .poll(
      async () => {
        const resp = await page.request.get(`/api/v1/projects/${slug}/branches/${branchId}`)
        return ((await resp.json()) as { status: string }).status
      },
      { timeout: 30_000 },
    )
    .toBe('merged')

  await expect(page.getByText('Merged', { exact: false }).first()).toBeVisible({
    timeout: 30_000,
  })

  const mainEventsResp = await page.request.get(`/api/v1/projects/${slug}/events?limit=50`)
  expect(mainEventsResp.status(), await mainEventsResp.text()).toBe(200)
  const mainEvents = ((await mainEventsResp.json()) as { items: { name: string }[] }).items
  expect(mainEvents.map((event) => event.name)).toContain('checkout_done')
})
