import { describe, expect, it } from 'vitest'
import type { MetaFieldDefinition } from '@/types'
import { branchTicket, ticketKeyFromBranchName, ticketMetaField } from './branchTicket'

const field = (over: Partial<MetaFieldDefinition>): MetaFieldDefinition => ({
  id: 'mf-1',
  project_id: 'p',
  name: 'jira',
  display_name: 'Jira',
  field_type: 'string',
  is_required: false,
  enum_options: null,
  default_value: null,
  link_template: 'https://tracker.example/browse/${value}',
  order: 0,
  sensitivity: 'none',
  ...over,
})

describe('ticketKeyFromBranchName', () => {
  it('reads a Jira-style key off the front of the name', () => {
    expect(ticketKeyFromBranchName('PROJ-4770')).toBe('PROJ-4770')
    expect(ticketKeyFromBranchName('PROJ-4500-2')).toBe('PROJ-4500')
    expect(ticketKeyFromBranchName('  AB1-7 checkout ')).toBe('AB1-7')
  })

  it('has nothing to say for a name that is not a key', () => {
    expect(ticketKeyFromBranchName('checkout-v2')).toBeNull()
    expect(ticketKeyFromBranchName('proj-4770')).toBeNull()
    expect(ticketKeyFromBranchName('4770')).toBeNull()
  })
})

describe('ticketMetaField', () => {
  it('is the first string field whose template can take a key', () => {
    const url = field({ id: 'mf-url', field_type: 'url', link_template: null })
    const bare = field({ id: 'mf-bare', link_template: null })
    const jira = field({ id: 'mf-jira' })
    expect(ticketMetaField([url, bare, jira])?.id).toBe('mf-jira')
    expect(ticketMetaField([url, bare])).toBeNull()
  })
})

describe('branchTicket', () => {
  it('joins the branch name and the linking field into one href', () => {
    expect(branchTicket('PROJ-4770', [field({})])).toEqual({
      key: 'PROJ-4770',
      href: 'https://tracker.example/browse/PROJ-4770',
      field: field({}),
    })
  })

  it('needs both halves', () => {
    expect(branchTicket('PROJ-4770', [field({ link_template: null })])).toBeNull()
    expect(branchTicket('release-notes', [field({})])).toBeNull()
    expect(branchTicket(null, [field({})])).toBeNull()
  })
})

describe('branchTicket link scheme', () => {
  // The backend only checks the template holds the placeholder, so a template
  // such as `javascript:` or `file:` reaches here; the meta-field links refuse
  // it (resolveMetaFieldHref), and the branch page must not make it a link either.
  it('builds no link from a template whose scheme the meta-field links refuse', () => {
    for (const template of [
      'javascript:alert(1)//${value}',
      'data:text/html,${value}',
      'file:///share/${value}',
      ' JavaScript:void(0)//${value}',
    ]) {
      expect(branchTicket('PROJ-1', [field({ link_template: template })])).toBeNull()
    }
  })

  it('keeps http(s), mailto and relative templates', () => {
    for (const template of [
      'https://tracker.example/browse/${value}',
      'mailto:team@example.com?subject=${value}',
      '/wiki/${value}',
    ]) {
      expect(branchTicket('PROJ-1', [field({ link_template: template })])?.href).toBe(
        template.replace('${value}', 'PROJ-1'),
      )
    }
  })
})
