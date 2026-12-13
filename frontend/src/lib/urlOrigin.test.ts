import { describe, expect, it } from 'vitest'
import { normalizeHost, urlOrigin, urlOriginChanged } from './urlOrigin'

describe('urlOrigin', () => {
  it.each([
    'https://acme.atlassian.net',
    'https://ACME.Atlassian.NET',
    'https://acme.atlassian.net.',
    'https://acme.atlassian.net:443',
    'https://acme.atlassian.net.:443/',
    'https://acme.atlassian.net/jira/some/path?x=1',
    '  https://acme.atlassian.net/  ',
  ])('reads %s as the same origin', (variant) => {
    expect(urlOrigin(variant)).toBe('https://acme.atlassian.net')
  })

  it('keeps a non-default port, the scheme and IPv6 brackets', () => {
    expect(urlOrigin('https://acme.atlassian.net:8443')).toBe('https://acme.atlassian.net:8443')
    expect(urlOrigin('http://acme.atlassian.net')).toBe('http://acme.atlassian.net')
    expect(urlOrigin('https://[2001:DB8::1]:443/x')).toBe('https://[2001:db8::1]')
  })

  it('has no origin for what is not a URL', () => {
    expect(urlOrigin('')).toBeNull()
    expect(urlOrigin(null)).toBeNull()
    expect(urlOrigin('not a url')).toBeNull()
  })
})

describe('urlOriginChanged', () => {
  it('is false for spellings of the same origin and true for another host', () => {
    expect(urlOriginChanged('https://acme.atlassian.net', 'https://ACME.atlassian.net.:443/')).toBe(false)
    expect(urlOriginChanged('https://acme.atlassian.net', 'https://evil.example.com')).toBe(true)
  })

  it('counts naming a site where none was saved as a change', () => {
    expect(urlOriginChanged('', 'https://acme.atlassian.net')).toBe(true)
    expect(urlOriginChanged('', '')).toBe(false)
  })
})

describe('normalizeHost', () => {
  it('lowercases and drops the trailing dot', () => {
    expect(normalizeHost(' DB.Example.com. ')).toBe('db.example.com')
  })
})
