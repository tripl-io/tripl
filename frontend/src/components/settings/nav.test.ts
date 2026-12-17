import { describe, expect, it } from 'vitest'
import { sectionIsWide } from './nav'

describe('sectionIsWide', () => {
  it('widens the sections built around a table', () => {
    expect(sectionIsWide('data-sources')).toBe(true)
    expect(sectionIsWide('api-keys')).toBe(true)
  })

  it('keeps the people and project sections narrow, so the title and Save bar stay put between project tabs', () => {
    for (const path of ['project/members', 'members', 'organization/groups', 'invitations', 'project/check-runs']) {
      expect(sectionIsWide(path)).toBe(false)
    }
  })
})
