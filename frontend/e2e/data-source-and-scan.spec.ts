import { randomUUID } from 'node:crypto'

import { expect, signInAsOwner, test } from './fixtures'

/**
 * Full Postgres data source + scan lifecycle against the compose stack's own
 * Postgres database (no TLS): create + Test connection -> edit name -> create
 * Catalog-only scan -> preview -> run to completion -> verify event created ->
 * delete scan -> delete data source with confirmation.
 */
test('connects Postgres, edits it, runs a scan, and cleans both up', async ({ page }) => {
  await signInAsOwner(page)
  const suffix = randomUUID().slice(0, 8)
  const initialName = `E2E PG ${suffix}`
  const updatedName = `E2E PG Renamed ${suffix}`
  const scanName = `E2E Scan ${suffix}`
  const slug = `e2e-scan-${suffix}`
  let dataSourceId: string | null = null
  let scanId: string | null = null

  try {
    // 1. Create Postgres data source and test connection inside the dialog.
    await page.goto('/settings/data-sources')
    await page.getByRole('button', { name: 'New data source' }).first().click({ timeout: 60_000 })
    const createDialog = page.getByRole('dialog', { name: /New data source/ })
    await createDialog.getByLabel('Type', { exact: true }).selectOption('postgres')
    await createDialog.getByLabel('Name', { exact: true }).fill(initialName)
    await createDialog.getByLabel('Host', { exact: true }).fill('postgres')
    await createDialog.getByLabel('Port', { exact: true }).fill('5432')
    await createDialog.getByLabel('Database', { exact: true }).fill('tripl')
    await createDialog.getByLabel('Username', { exact: true }).fill('tripl')
    await createDialog.getByLabel('Password', { exact: true }).fill('tripl')
    await createDialog.getByLabel('SSL mode', { exact: true }).selectOption('disable')

    const testRespWait = page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        new URL(response.url()).pathname.endsWith('/data-sources/test'),
      { timeout: 30_000 },
    )
    await createDialog.getByRole('button', { name: 'Test connection', exact: true }).click()
    const testResp = await testRespWait
    expect(testResp.status(), await testResp.text()).toBe(200)
    const testBody = (await testResp.json()) as { success: boolean; message: string }
    expect(testBody.success, testBody.message).toBe(true)
    await expect(createDialog.getByText(testBody.message, { exact: true })).toBeVisible()

    const createRespWait = page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        new URL(response.url()).pathname.endsWith('/data-sources'),
      { timeout: 30_000 },
    )
    await createDialog.getByRole('button', { name: 'Create data source', exact: true }).click()
    const createResp = await createRespWait
    expect(createResp.status(), await createResp.text()).toBe(201)
    dataSourceId = ((await createResp.json()) as { id: string }).id
    await expect(createDialog).toBeHidden()

    // 2. Rename the data source and verify across reload.
    const initialCard = page
      .locator('div')
      .filter({ has: page.getByRole('button', { name: `Delete data source ${initialName}` }) })
      .last()
    await initialCard.getByRole('button', { name: 'Edit', exact: true }).click()
    const editDialog = page.getByRole('dialog', { name: 'Edit data source' })
    await editDialog.getByLabel('Name', { exact: true }).fill(updatedName)
    await editDialog.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(editDialog).toBeHidden()
    await page.reload()
    await expect(
      page.getByRole('button', { name: `Delete data source ${updatedName}` }),
    ).toBeVisible({ timeout: 60_000 })

    // 3. Create project and scan config via UI.
    const projectResp = await page.request.post('/api/v1/projects', {
      data: { name: `E2E Scan Project ${suffix}`, slug },
    })
    expect(projectResp.status(), await projectResp.text()).toBe(201)

    await page.goto(`/p/${slug}/scans`)
    await page.getByRole('button', { name: /New scan/ }).first().click({ timeout: 60_000 })
    await expect(page.getByRole('heading', { name: 'New scan' })).toBeVisible({ timeout: 60_000 })

    await page.getByLabel('Catalog only').check()
    await page.locator('#scan-name').fill(scanName)
    await page.locator('#scan-data-source').selectOption(dataSourceId)

    const sql =
      "SELECT 'e2e_scan_event' AS event_name, 'checkout' AS page_name, created_at AS event_time FROM projects LIMIT 5"
    const editor = page.locator('[aria-label="SQL base query"][contenteditable="true"]')
    await editor.click()
    await page.keyboard.press('ControlOrMeta+a')
    await page.keyboard.insertText(sql)

    await page.getByRole('button', { name: 'Load preview', exact: true }).click()
    const eventNameColumn = page.locator('#scan-event-type-column')
    await expect(eventNameColumn).toBeEnabled({ timeout: 60_000 })
    await eventNameColumn.selectOption('event_name')
    await page.locator('#scan-time-column').selectOption('event_time')

    const scanCreateWait = page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        new URL(response.url()).pathname.endsWith(`/projects/${slug}/scans`),
      { timeout: 30_000 },
    )
    await page.getByRole('button', { name: 'Create scan', exact: true }).click()
    const scanCreateResp = await scanCreateWait
    expect(scanCreateResp.status(), await scanCreateResp.text()).toBe(201)
    scanId = ((await scanCreateResp.json()) as { id: string }).id

    // 4. Run scan and wait for completion.
    await page.goto(`/p/${slug}/scans`)
    await page.getByRole('button', { name: `Run ${scanName} now` }).click({ timeout: 60_000 })
    await expect
      .poll(
        async () => {
          const jobsResp = await page.request.get(
            `/api/v1/projects/${slug}/scans/${scanId}/jobs`,
          )
          if (!jobsResp.ok()) return 'error'
          const jobs = (await jobsResp.json()) as { status: string }[]
          return jobs[0]?.status ?? 'none'
        },
        { timeout: 120_000, intervals: [2_000] },
      )
      .toBe('completed')

    const eventsResp = await page.request.get(`/api/v1/projects/${slug}/events?limit=50`)
    expect(eventsResp.status(), await eventsResp.text()).toBe(200)
    const eventsBody = (await eventsResp.json()) as { items: { name: string }[] }
    expect(eventsBody.items.map((event) => event.name)).toContain('page_name=checkout')

    // 5. Delete scan through its Configuration tab.
    await page.goto(`/p/${slug}/scans/${scanId}?tab=configuration`)
    await expect(page.getByText('Danger zone', { exact: true })).toBeVisible({ timeout: 60_000 })
    await page.getByRole('button', { name: 'Delete', exact: true }).click({ timeout: 60_000 })
    const deleteScanDialog = page.getByRole('alertdialog', { name: 'Delete scan' })
    await expect(deleteScanDialog).toBeVisible()
    const deleteScanWait = page.waitForResponse(
      (response) =>
        response.request().method() === 'DELETE' &&
        new URL(response.url()).pathname.endsWith(`/projects/${slug}/scans/${scanId}`),
      { timeout: 30_000 },
    )
    await deleteScanDialog.getByRole('button', { name: 'Delete', exact: true }).click()
    expect((await deleteScanWait).status()).toBe(204)
    await expect(deleteScanDialog).toBeHidden()
    scanId = null

    // 6. Delete data source with confirmation (fresh load so scan_count is 0).
    await page.goto('/settings/data-sources')
    await page.getByRole('button', { name: `Delete data source ${updatedName}` }).click({
      timeout: 60_000,
    })
    const deleteDsDialog = page.getByRole('alertdialog', { name: 'Delete data source' })
    await expect(deleteDsDialog).toBeVisible()
    const confirmInput = deleteDsDialog.getByRole('textbox')
    if ((await confirmInput.count()) > 0) {
      await confirmInput.fill(updatedName)
    }
    const deleteDsWait = page.waitForResponse(
      (response) =>
        response.request().method() === 'DELETE' &&
        new URL(response.url()).pathname.endsWith(`/data-sources/${dataSourceId}`),
      { timeout: 30_000 },
    )
    await deleteDsDialog.getByRole('button', { name: 'Delete', exact: true }).click()
    expect((await deleteDsWait).status()).toBe(204)
    await expect(deleteDsDialog).toBeHidden()
    await expect(
      page.getByRole('button', { name: `Delete data source ${updatedName}` }),
    ).toHaveCount(0)
    dataSourceId = null
  } finally {
    if (scanId) {
      await page.request.delete(`/api/v1/projects/${slug}/scans/${scanId}`)
    }
    if (dataSourceId) {
      await page.request.delete(`/api/v1/data-sources/${dataSourceId}`)
    }
  }
})
