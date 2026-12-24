import { Suspense } from 'react'
import { act, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'sonner'
import { ErrorBoundary } from '@/components/error-boundary'
import { withThrowingStorage } from '@/test/storage'
import {
  CHUNK_RELOAD_KEY,
  CHUNK_RELOAD_WINDOW_MS,
  RELOAD_DECLINED_AFTER_MS,
  isChunkLoadError,
  lazyWithReload,
} from './lazyWithReload'

const chunkError = () =>
  new TypeError('Failed to fetch dynamically imported module: /assets/Page-abc.js')

function stubReload() {
  const reload = vi.fn()
  vi.stubGlobal('location', { ...window.location, reload })
  return reload
}

function renderLazy(factory: () => Promise<{ default: () => React.ReactElement }>) {
  const Page = lazyWithReload(factory)
  return render(
    <ErrorBoundary>
      <Suspense fallback={<p>Loading</p>}>
        <Page />
      </Suspense>
    </ErrorBoundary>,
  )
}

beforeEach(() => {
  sessionStorage.clear()
})

describe('lazyWithReload', () => {
  it('reloads once when a chunk from a previous deploy is gone', async () => {
    const reload = stubReload()
    renderLazy(() => Promise.reject(chunkError()))

    await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(Number(sessionStorage.getItem(CHUNK_RELOAD_KEY))).toBeGreaterThan(0)
  })

  // A page with a draft asks before unloading; on "Stay" the document lives on.
  it('says why the page is still loading when the reload was declined', async () => {
    vi.useFakeTimers()
    try {
      const reload = stubReload()
      const warning = vi.spyOn(toast, 'warning').mockReturnValue('id')
      renderLazy(() => Promise.reject(chunkError()))
      await act(() => vi.advanceTimersByTimeAsync(0))
      expect(reload).toHaveBeenCalledTimes(1)
      expect(warning).not.toHaveBeenCalled()

      await act(() => vi.advanceTimersByTimeAsync(RELOAD_DECLINED_AFTER_MS))

      expect(warning).toHaveBeenCalledWith(
        'A newer version of tripl was deployed',
        expect.objectContaining({ duration: Infinity }),
      )
      // Still the loading state: an error card would replace the draft.
      expect(screen.getByText('Loading')).toBeInTheDocument()
      const options = warning.mock.calls[0]![1] as unknown as {
        action: { onClick: (event: { preventDefault: () => void }) => void }
      }
      const preventDefault = vi.fn()
      options.action.onClick({ preventDefault })
      expect(reload).toHaveBeenCalledTimes(2)
      // Keeps the toast, so declining this reload too still leaves the reason up.
      expect(preventDefault).toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not loop: a second failure after the reload reaches the error boundary', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const reload = stubReload()
    sessionStorage.setItem(CHUNK_RELOAD_KEY, String(Date.now()))
    renderLazy(() => Promise.reject(chunkError()))

    expect(await screen.findByRole('button', { name: /Reload page/ })).toBeInTheDocument()
    expect(reload).not.toHaveBeenCalled()
  })

  it('recovers the next deploy: a reload long past the window does not block another', async () => {
    const reload = stubReload()
    sessionStorage.setItem(CHUNK_RELOAD_KEY, String(Date.now() - CHUNK_RELOAD_WINDOW_MS - 1))
    renderLazy(() => Promise.reject(chunkError()))

    await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
  })

  // A page chunk loading fine says nothing about the chart / SQL editor /
  // settings tab it lazily loads in turn. Clearing the guard on that success
  // let a permanently missing nested chunk reload the tab forever.
  it('does not loop on a missing nested chunk after its parent page loaded', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const reload = stubReload()
    sessionStorage.setItem(CHUNK_RELOAD_KEY, String(Date.now()))
    const Nested = lazyWithReload<() => React.ReactElement>(() => Promise.reject(chunkError()))
    renderLazy(() =>
      Promise.resolve({
        default: () => (
          <Suspense fallback={<p>Loading chart</p>}>
            <Nested />
          </Suspense>
        ),
      }),
    )

    expect(await screen.findByRole('button', { name: /Reload page/ })).toBeInTheDocument()
    expect(reload).not.toHaveBeenCalled()
  })

  it('does not reload for an error that is not a chunk failure', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const reload = stubReload()
    renderLazy(() => Promise.reject(new Error('t is not iterable')))

    expect(await screen.findByRole('button', { name: /Try again/ })).toBeInTheDocument()
    expect(reload).not.toHaveBeenCalled()
    expect(sessionStorage.getItem(CHUNK_RELOAD_KEY)).toBeNull()
  })

  // with site data blocked every sessionStorage call throws. That used
  // to turn a module that DID load into a rejection, so no lazy page rendered.
  it('renders a loaded page when sessionStorage throws', async () => {
    withThrowingStorage()
    renderLazy(() => Promise.resolve({ default: () => <p>Loaded page</p> }))

    expect(await screen.findByText('Loaded page')).toBeInTheDocument()
  })

  it('surfaces the original error, without reloading, when storage cannot hold the guard', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    withThrowingStorage()
    const reload = stubReload()
    renderLazy(() => Promise.reject(chunkError()))

    expect(
      await screen.findByRole('heading', { name: 'The app needs a reload' }),
    ).toBeInTheDocument()
    expect(reload).not.toHaveBeenCalled()
  })
})

describe('isChunkLoadError', () => {
  it.each([
    'Failed to fetch dynamically imported module: /assets/x.js',
    'Importing a module script failed.',
    'error loading dynamically imported module: /assets/x.js',
  ])('recognises %s', (message) => {
    expect(isChunkLoadError(new TypeError(message))).toBe(true)
  })

  it('ignores other errors', () => {
    expect(isChunkLoadError(new Error('t is not iterable'))).toBe(false)
    expect(isChunkLoadError('Failed to fetch dynamically imported module')).toBe(false)
  })
})
