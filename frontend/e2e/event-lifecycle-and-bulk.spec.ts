import { randomUUID } from 'node:crypto'

import { expect, test } from './fixtures'

/**
 * Event edit and bulk lifecycle journey on a real stack:
 * seed an event type with one field and 3 draft events -> edit description and
 * field value on event 1 and verify persistence across reload -> bulk set
 * status to Live on events 1 and 2 and verify -> bulk delete event 3 with
 * confirmation and verify 404.
 */
test('edits an event, bulk updates status, and bulk deletes with confirmation', async ({
  page,
  account,
}) => {
  expect(account.email).toBeTruthy()
  const slug = `e2e-ev-bulk-${randomUUID().slice(0, 8)}`

  const projectResp = await page.request.post('/api/v1/projects', {
    data: { name: 'Event lifecycle and bulk e2e', slug },
  })
  expect(projectResp.status(), await projectResp.text()).toBe(201)

  const typeResp = await page.request.post(`/api/v1/projects/${slug}/event-types`, {
    data: { name: 'track', display_name: 'Track' },
  })
  expect(typeResp.status(), await typeResp.text()).toBe(201)
  const typeId = ((await typeResp.json()) as { id: string }).id

  const fieldResp = await page.request.post(
    `/api/v1/projects/${slug}/event-types/${typeId}/fields`,
    {
      data: {
        name: 'screen_name',
        display_name: 'Screen name',
        field_type: 'string',
        required: false,
      },
    },
  )
  expect(fieldResp.status(), await fieldResp.text()).toBe(201)
  const fieldId = ((await fieldResp.json()) as { id: string }).id

  const ids: string[] = []
  for (const name of ['e2e_ev_1', 'e2e_ev_2', 'e2e_ev_3']) {
    const resp = await page.request.post(`/api/v1/projects/${slug}/events`, {
      data: { event_type_id: typeId, name, status: 'draft' },
    })
    expect(resp.status(), await resp.text()).toBe(201)
    ids.push(((await resp.json()) as { id: string }).id)
  }
  const [ev1Id, ev2Id, ev3Id] = ids as [string, string, string]

  // 1. Edit event 1's description and field value, then verify persistence.
  await page.goto(`/p/${slug}/events`)
  await expect(page.getByText('e2e_ev_1')).toBeVisible({ timeout: 60_000 })
  await page.getByRole('button', { name: 'Edit e2e_ev_1' }).click()
  const descriptionInput = page.locator('#form-description')
  await expect(descriptionInput).toBeVisible({ timeout: 60_000 })
  await descriptionInput.fill('Updated from E2E')
  await page.locator(`#field-${fieldId}`).fill('checkout_screen')

  const saveWait = page.waitForResponse(
    (response) =>
      response.request().method() === 'PATCH' &&
      new URL(response.url()).pathname.endsWith(`/projects/${slug}/events/${ev1Id}`),
    { timeout: 30_000 },
  )
  await page.getByRole('button', { name: 'Save event', exact: true }).click()
  expect((await saveWait).status()).toBe(200)

  await page.reload()
  const ev1Resp = await page.request.get(`/api/v1/projects/${slug}/events/${ev1Id}`)
  expect(ev1Resp.status(), await ev1Resp.text()).toBe(200)
  const ev1Body = (await ev1Resp.json()) as {
    description: string | null
    field_values: { field_definition_id: string; value: string }[]
  }
  expect(ev1Body.description).toBe('Updated from E2E')
  expect(ev1Body.field_values).toContainEqual(
    expect.objectContaining({ field_definition_id: fieldId, value: 'checkout_screen' }),
  )

  // 2. Bulk update status to Live on events 1 and 2.
  await page.goto(`/p/${slug}/events`)
  await expect(page.getByRole('checkbox', { name: 'Select e2e_ev_1' })).toBeVisible({
    timeout: 60_000,
  })
  await page.getByRole('checkbox', { name: 'Select e2e_ev_1' }).click()
  await page.getByRole('checkbox', { name: 'Select e2e_ev_2' }).click()
  await page.getByRole('combobox', { name: 'Set status' }).click()

  const bulkUpdateWait = page.waitForResponse(
    (response) =>
      response.request().method() === 'POST' &&
      new URL(response.url()).pathname.endsWith(`/projects/${slug}/events/bulk-update`),
    { timeout: 30_000 },
  )
  await page.getByRole('option', { name: 'Live', exact: true }).click()
  expect((await bulkUpdateWait).status()).toBe(204)

  await page.reload()
  for (const id of [ev1Id, ev2Id]) {
    const resp = await page.request.get(`/api/v1/projects/${slug}/events/${id}`)
    expect(resp.status(), await resp.text()).toBe(200)
    expect(((await resp.json()) as { status: string }).status).toBe('live')
  }

  // 3. Bulk delete event 3 with confirmation and verify 404.
  await expect(page.getByRole('checkbox', { name: 'Select e2e_ev_3' })).toBeVisible({
    timeout: 60_000,
  })
  await page.getByRole('checkbox', { name: 'Select e2e_ev_3' }).click()
  await page.getByRole('button', { name: 'Delete selected' }).click()

  const confirmDialog = page.getByRole('alertdialog', { name: 'Delete selected events' })
  await expect(confirmDialog).toBeVisible()
  const bulkDeleteWait = page.waitForResponse(
    (response) =>
      response.request().method() === 'POST' &&
      new URL(response.url()).pathname.endsWith(`/projects/${slug}/events/bulk-delete`),
    { timeout: 30_000 },
  )
  await confirmDialog.getByRole('button', { name: 'Delete', exact: true }).click()
  expect((await bulkDeleteWait).status()).toBe(204)

  const deletedResp = await page.request.get(`/api/v1/projects/${slug}/events/${ev3Id}`)
  expect(deletedResp.status()).toBe(404)
})
