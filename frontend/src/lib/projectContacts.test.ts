import { describe, expect, it } from 'vitest'
import type { ProjectMember, UserListItem } from '@/types'
import { joinNames, personLabel, projectEditors, projectOwners } from './projectContacts'
import { findStartHereNote } from './startHereNote'
import type { DocSummary } from '@/types/docs'

function user(id: string, role: UserListItem['role'], name: string | null = id): UserListItem {
  return { id, email: `${id}@example.com`, name, role, created_at: '2026-01-01T00:00:00Z' }
}

function member(user_id: string, role: ProjectMember['role']): ProjectMember {
  return { user_id, name: user_id, email: `${user_id}@example.com`, role, added_at: '2026-01-01T00:00:00Z' }
}

describe('projectContacts', () => {
  it('lists owners before admins and leaves members out', () => {
    const owners = projectOwners([user('a', 'admin'), user('m', 'member'), user('o', 'owner')])
    expect(owners.map((owner) => owner.id)).toEqual(['o', 'a'])
  })

  it('lists explicit editors who are not already owners', () => {
    const editors = projectEditors(
      [member('e', 'editor'), member('v', 'viewer'), member('o', 'editor')],
      new Set(['o']),
    )
    expect(editors.map((editor) => editor.user_id)).toEqual(['e'])
  })

  it('labels a person by name, else by the local part of the address', () => {
    expect(personLabel({ name: '  Ana ', email: 'ana@example.com' })).toBe('Ana')
    expect(personLabel({ name: null, email: 'ben.b@example.com' })).toBe('ben.b')
    expect(personLabel({ name: ' ', email: 'chris@example.com' })).toBe('chris')
    // The project-member list sends the address as the name when there is none.
    expect(personLabel({ name: 'dee@example.com', email: 'dee@example.com' })).toBe('dee')
  })

  it('joins names as a sentence, capping long lists', () => {
    expect(joinNames([])).toBe('')
    expect(joinNames(['Ana'])).toBe('Ana')
    expect(joinNames(['Ana', 'Ben'])).toBe('Ana and Ben')
    expect(joinNames(['Ana', 'Ben', 'Chris'])).toBe('Ana, Ben and Chris')
    expect(joinNames(['Ana', 'Ben', 'Chris', 'Dee', 'Eve'])).toBe('Ana, Ben, Chris and 2 more')
  })
})

describe('findStartHereNote', () => {
  function doc(path: string, title: string, scope: DocSummary['scope'] = 'project'): DocSummary {
    return { scope, path, title } as DocSummary
  }

  it('finds the note by its path first, then by its title', () => {
    expect(findStartHereNote([doc('a.md', 'Start here'), doc('Start-Here.md', 'Welcome')])?.path).toBe('Start-Here.md')
    expect(findStartHereNote([doc('team/onboarding.md', ' start here ')])?.path).toBe('team/onboarding.md')
  })

  it('ignores organization notes and answers null without one', () => {
    expect(findStartHereNote([doc('start-here.md', 'Start here', 'organization')])).toBeNull()
    expect(findStartHereNote([doc('a.md', 'Other')])).toBeNull()
    expect(findStartHereNote(undefined)).toBeNull()
  })
})

describe('joinNames with "or"', () => {
  it('offers a choice of people', () => {
    expect(joinNames(['Ana', 'Ben'], 3, 'or')).toBe('Ana or Ben')
    expect(joinNames(['Ana', 'Ben', 'Chris', 'Dee'], 2, 'or')).toBe('Ana, Ben or 2 more')
  })
})
