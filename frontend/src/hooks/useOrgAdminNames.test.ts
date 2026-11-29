import { describe, expect, it } from 'vitest'

import { adminNames } from './useOrgAdminNames'

describe('adminNames', () => {
  it('names owners before admins, skips members and falls back to the address', () => {
    expect(
      adminNames([
        { name: 'Mia', email: 'mia@example.com', role: 'member' },
        { name: null, email: 'admin@example.com', role: 'admin' },
        { name: 'Ann Lee', email: 'ann@example.com', role: 'owner' },
      ]),
    ).toEqual(['Ann Lee', 'admin@example.com'])
  })

  it('stops at three names', () => {
    const owners = ['a', 'b', 'c', 'd'].map((name) => ({
      name,
      email: `${name}@example.com`,
      role: 'owner' as const,
    }))
    expect(adminNames(owners)).toEqual(['a', 'b', 'c'])
  })
})
