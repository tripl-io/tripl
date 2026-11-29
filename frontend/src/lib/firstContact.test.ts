import { describe, expect, it } from 'vitest'

import { INVITED_FACTS, NOTHING_TO_SET_UP, WHAT_TRIPL_IS, inviteMessage } from './firstContact'

describe('inviteMessage', () => {
  it('names the organization, says what tripl is and ends with the link', () => {
    const text = inviteMessage({ organizationName: 'Acme', link: 'https://tripl.example/invite/t' })

    expect(text.split('\n\n')).toEqual([
      'I’ve invited you to join Acme on tripl.',
      `${WHAT_TRIPL_IS} ${NOTHING_TO_SET_UP} You get those messages, each with a link to the event.`,
      'Accept the invitation here (the link works once): https://tripl.example/invite/t',
    ])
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
})
