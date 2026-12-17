import { describe, expect, it } from 'vitest'
import { sectionIsWide } from './nav'

describe('sectionIsWide', () => {
  it('widens the sections built around a table', () => {
    expect(sectionIsWide('data-sources')).toBe(true)
  })

  it('keeps the people and project sections narrow, (an API key is a row, not a table), so the title and Save bar stay put between project tabs', () => {
    for (const path of ['project/members', 'members', 'organization/groups', 'invitations', 'project/check-runs', 'api-keys']) {
      expect(sectionIsWide(path)).toBe(false)
    }
  })
})
