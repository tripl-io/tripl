import { randomUUID } from 'node:crypto'

import { expect, signInAsOwner, test } from './fixtures'

test('hourly confirmation is optional and saved per rule', async ({ page }) => {
  await signInAsOwner(page)
  const slug = `e2e-confirm-${randomUUID().slice(0, 8)}`
  const project = await page.request.post('/api/v1/projects', {
    data: { name: 'Confirmation test', slug, description: '' },
  })
  expect(project.status(), await project.text()).toBe(201)
  const destination = await page.request.post(`/api/v1/projects/${slug}/alert-destinations`, {
    data: { type: 'email', name: 'Test destination', email_recipients: 'alerts@example.com' },
  })
  expect(destination.status(), await destination.text()).toBe(201)
  await page.goto(`/p/${slug}/alerting`)
  await page.getByRole('tab', { name: /^Rules/ }).click({ timeout: 60_000 })
  const add = page.getByRole('button', { name: 'New rule', exact: true }).first()
  await add.click()
  const dialog = page.getByRole('dialog')
  const checkbox = dialog.getByRole('checkbox', { name: 'Confirm noisy hourly counts' })
  await expect(checkbox).not.toBeChecked()
  await dialog.getByLabel('Name', { exact: true }).fill('Quiet alerts')
  await checkbox.check()
  await dialog.getByRole('button', { name: 'Create rule', exact: true }).click()
  await expect(dialog).toBeHidden()
  await page.getByRole('button', { name: 'Edit rule Quiet alerts' }).click()
  await expect(checkbox).toBeChecked()
  await checkbox.uncheck()
  await dialog.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(dialog).toBeHidden()
  await page.getByRole('button', { name: 'Edit rule Quiet alerts' }).click()
  await expect(checkbox).not.toBeChecked()
})
