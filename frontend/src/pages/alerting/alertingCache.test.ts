import { QueryClient } from '@tanstack/react-query'
import { describe, expect, it } from 'vitest'

import { alertInboxGroupItemKey } from '@/lib/queryKeys'

import { invalidateAlertingConfig } from './alertingCache'

describe('invalidateAlertingConfig', () => {
  it('reaches the incident pinned by a link, which lives outside the list key', () => {
    const queryClient = new QueryClient()
    const key = alertInboxGroupItemKey('demo', 'grp-1')
    queryClient.setQueryData(key, {})

    invalidateAlertingConfig(queryClient, 'demo')

    expect(queryClient.getQueryState(key)?.isInvalidated).toBe(true)
  })
})
