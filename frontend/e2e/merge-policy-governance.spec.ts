import { randomUUID } from 'node:crypto'

import { expect, signInAsOwner, test } from './fixtures'

/**
 * The old Plan rules address redirects to Plan branches, where the Merge policy
 * dialog lists the gates a plan change passes and, in Community, says
 * organization rules are tripl Enterprise's; Organization settings carry the
 * Plan governance teaser where its page would be. All real stack: nothing here
 * is mocked.
 */
test('the Merge policy lists the merge gates and the organization rules are an Enterprise teaser', async ({ page }) => {
  await signInAsOwner(page)
  const slug = `e2e-merge-policy-${randomUUID().slice(0, 8)}`
  const created = await page.request.post('/api/v1/projects', {
    data: { name: 'Merge policy e2e', slug, description: '' },
  })
  expect(created.status(), await created.text()).toBe(201)

  await page.goto(`/settings/project/plan-rules?project=${slug}`)
  // A route's first visit compiles it on the dev server: give it time.
  await expect(page).toHaveURL(new RegExp(`/p/${slug}/branches`), { timeout: 60_000 })
  const dialog = page.getByRole('dialog', { name: 'Merge policy' })
  await expect(dialog).toBeVisible({ timeout: 60_000 })
  await expect(dialog.getByText('Also checked on every merge', { exact: true })).toBeVisible()
  await expect(dialog.getByText(/needs one of its owners’ approval/)).toBeVisible()
  await expect(dialog.getByText('Organization rules are part of tripl Enterprise.', { exact: true })).toBeVisible()
  await expect(dialog.getByRole('link', { name: 'Compare editions', exact: true })).toHaveAttribute(
    'href',
    'https://docs.tripl.io/editions',
  )

  // The settings rail no longer has a Plan rules item.
  await page.goto(`/settings/project/general?project=${slug}`)
  await expect(page.getByRole('link', { name: 'Detection settings', exact: true })).toBeVisible({ timeout: 60_000 })
  await expect(page.getByRole('link', { name: 'Plan rules', exact: true })).toHaveCount(0)

  await page.goto('/settings/organization/governance')
  await expect(
    page.getByRole('heading', { name: 'Plan governance: part of tripl Enterprise', exact: true }),
  ).toBeVisible({ timeout: 60_000 })
  await expect(page.getByRole('link', { name: 'Compare editions', exact: true })).toBeVisible()
})
