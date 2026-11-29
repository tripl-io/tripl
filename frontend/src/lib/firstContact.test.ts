import { describe, expect, it } from 'vitest'

import { INVITED_FACTS, NOTHING_TO_SET_UP, WHAT_TRIPL_IS, inviteMessage } from './firstContact'

describe('inviteMessage', () => {
  it('names the organization, says what tripl is and ends with the link', () => {
    const text = inviteMessage({ organizationName: 'Acme', link: 'https://tripl.example/invite/t' })

    expect(text.split('\n\n')).toEqual([
      'I’ve invited you to join Acme on tripl.',
      `${WHAT_TRIPL_IS} ${NOTHING_TO_SET_UP} You get those messages.`,
      'Accept the invitation here (the link works once): https://tripl.example/invite/t',
    ])
  })

  it('tells an admin or an owner only what tripl is: they are invited to run it', () => {
    for (const role of ['admin', 'owner']) {
      const text = inviteMessage({ organizationName: 'Acme', link: 'L', role })

      expect(text.split('\n\n')[1]).toBe(WHAT_TRIPL_IS)
      expect(text).not.toContain(NOTHING_TO_SET_UP)
    }
  })

  it('says just "tripl" when the organization is not known', () => {
    expect(inviteMessage({ organizationName: null, link: 'L' })).toMatch(
      /^I’ve invited you to join tripl\./,
    )
  })
})

describe('INVITED_FACTS', () => {
  it('answers the three questions an invited analyst asks, in order', () => {
    expect(INVITED_FACTS.map((fact) => fact.title)).toEqual([
      'What it is for you',
      'What will arrive',
      'What is expected of you',
    ])
  })

  it('never says an incident closes by itself: an untouched one stays open', () => {
    for (const fact of INVITED_FACTS) expect(fact.body).not.toMatch(/on its own/)
  })
})
