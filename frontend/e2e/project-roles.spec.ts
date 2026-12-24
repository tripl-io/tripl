import { randomUUID } from 'node:crypto'

import { expect, signInAsOwner, test } from './fixtures'

/**
 * Project role enforcement across two real browser contexts:
 * a freshly registered member added as `viewer` sees the project's events
 * without mutating controls; promoted to `editor`, the mutating controls
 * appear after reload.
 */
test('enforces viewer vs editor controls across two browser contexts', async ({ page, browser }, testInfo) => {
  await signInAsOwner(page)
  const suffix = randomUUID().slice(0, 8)
  const slug = `e2e-roles-${suffix}`

  const projectResp = await page.request.post('/api/v1/projects', {
    data: { name: `Roles e2e ${suffix}`, slug },
  })
  expect(projectResp.status(), await projectResp.text()).toBe(201)
  const typeResp = await page.request.post(`/api/v1/projects/${slug}/event-types`, {
    data: { name: 'track', display_name: 'Track' },
  })
  expect(typeResp.status(), await typeResp.text()).toBe(201)
  const typeId = ((await typeResp.json()) as { id: string }).id
  const evResp = await page.request.post(`/api/v1/projects/${slug}/events`, {
    data: { event_type_id: typeId, name: 'roles_sample_event' },
  })
  expect(evResp.status(), await evResp.text()).toBe(201)

  const memberCtx = await browser.newContext({ baseURL: testInfo.project.use.baseURL })
  try {
    const memberPage = await memberCtx.newPage()
    const memberName = `E2E Member ${suffix}`
    const memberEmail = `e2e-member-${suffix}@example.com`
    const regResp = await memberPage.request.post('/api/v1/auth/register', {
      data: { email: memberEmail, password: `E2e-${randomUUID()}`, name: memberName },
    })
    expect(regResp.status(), await regResp.text()).toBe(201)
    const memberId = ((await regResp.json()) as { id: string }).id

    // Owner adds the member as viewer from Project -> Access.
    await page.goto(`/settings/project/members?project=${slug}`)
    await page.locator('#project-member-user').selectOption(memberId, { timeout: 60_000 })
    await page.locator('#project-member-role').selectOption('viewer')
    const addWait = page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        new URL(response.url()).pathname.endsWith(`/projects/${slug}/members`),
      { timeout: 30_000 },
    )
    await page.getByRole('button', { name: 'Add member', exact: true }).click()
    expect((await addWait).status()).toBe(201)
    const roleSelect = page.getByLabel(`Role for ${memberName}`)
    await expect(roleSelect).toHaveValue('viewer')

    // Viewer sees the event, but no mutating controls.
    await memberPage.goto(`/p/${slug}/events`)
    await expect(memberPage.getByText('roles_sample_event')).toBeVisible({ timeout: 60_000 })
    await expect(memberPage.getByRole('button', { name: 'New event' })).toHaveCount(0)
    await expect(
      memberPage.getByRole('checkbox', { name: 'Select roles_sample_event' }),
    ).toHaveCount(0)
    await expect(
      memberPage.getByRole('button', { name: 'Edit roles_sample_event' }),
    ).toHaveCount(0)

    // Owner promotes the member to editor (no confirm dialog on promotion).
    const patchWait = page.waitForResponse(
      (response) =>
        response.request().method() === 'PATCH' &&
        new URL(response.url()).pathname.endsWith(`/projects/${slug}/members/${memberId}`),
      { timeout: 30_000 },
    )
    await roleSelect.selectOption('editor')
    expect((await patchWait).status()).toBe(200)

    // Reloading the member's context reveals mutating controls.
    await memberPage.reload()
    await expect(memberPage.getByText('roles_sample_event')).toBeVisible({ timeout: 60_000 })
    await expect(memberPage.getByRole('button', { name: 'New event' })).toBeVisible({
      timeout: 30_000,
    })
    await expect(
      memberPage.getByRole('button', { name: 'Edit roles_sample_event' }),
    ).toBeVisible({ timeout: 30_000 })
  } finally {
    await memberCtx.close()
  }
})
