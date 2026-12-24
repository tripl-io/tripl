import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ScanCreatePage } from './ScanConfigForm'
import { pickedTable, tableBaseQuery } from './scanTableQuery'
import { matchAmbientGet, recordUnhandledFetch } from '@/test/fetchGuard'

vi.mock('@uiw/react-codemirror', () => ({
  default: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
    <textarea aria-label="SQL base query" value={value} onChange={e => onChange(e.target.value)} />
  ),
}))

vi.mock('@/hooks/useBranch', () => ({
  useActiveBranchId: () => null,
}))

function json(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

const dataSource = {
  id: 'ds-1',
  name: 'Warehouse',
  db_type: 'clickhouse',
  host: 'h',
  port: 8123,
  database_name: 'analytics',
  username: 'u',
  password_set: true,
  connection_settings: {},
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

function setupFetch() {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (url.includes('/data-sources/') && url.includes('/schema')) {
      return json({ tables: [{ name: 'events', columns: [] }, { name: 'sandbox.clicks', columns: [] }] })
    }
    if (url.endsWith('/api/v1/data-sources')) return json([dataSource])
    if (url.includes('/event-types')) return json([])
    const ambient = matchAmbientGet(input, ['row-limits'], init)
    if (ambient) return ambient
    throw recordUnhandledFetch(url)
  })
}

function renderCreatePage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <ScanCreatePage slug="demo" onBack={() => {}} onCreated={() => {}} />
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('pickedTable', () => {
  it('reads the table back from the query picking it wrote', () => {
    const tables = ['sandbox.clicks', 'analytics.My-Events']
    expect(pickedTable(tableBaseQuery('sandbox.clicks'), tables)).toBe('sandbox.clicks')
    expect(pickedTable(tableBaseQuery('analytics.My-Events', 'postgres'), tables, 'postgres')).toBe(
      'analytics.My-Events',
    )
    expect(pickedTable('', tables)).toBe('')
    expect(pickedTable('SELECT a FROM events WHERE x = 1', tables)).toBeNull()
  })
})

describe('tableBaseQuery', () => {
  it('leaves plain names as they are', () => {
    expect(tableBaseQuery('sandbox.clicks', 'postgres')).toBe('SELECT * FROM sandbox.clicks')
    expect(tableBaseQuery('ANALYTICS.EVENTS', 'snowflake')).toBe('SELECT * FROM ANALYTICS.EVENTS')
  })

  it("quotes a part the warehouse would not read as written, in the dialect's quotes", () => {
    expect(tableBaseQuery('analytics.My-Events', 'postgres')).toBe('SELECT * FROM analytics."My-Events"')
    expect(tableBaseQuery('Analytics.Events', 'snowflake')).toBe('SELECT * FROM "Analytics"."Events"')
    expect(tableBaseQuery('my-project.events', 'bigquery')).toBe('SELECT * FROM `my-project`.events')
  })
})

describe('New scan: source, table, preview', () => {
  it('writes the base query from the picked table', async () => {
    setupFetch()
    renderCreatePage()

    const source = await screen.findByLabelText('Data source')
    await screen.findByRole('option', { name: 'Warehouse' })
    fireEvent.change(source, { target: { value: 'ds-1' } })

    const table = await screen.findByLabelText('Table')
    await screen.findByRole('option', { name: 'sandbox.clicks' })
    fireEvent.change(table, { target: { value: 'sandbox.clicks' } })

    expect(await screen.findByLabelText('SQL base query')).toHaveValue('SELECT * FROM sandbox.clicks')
  })

  it('steps aside once the query is written by hand', async () => {
    setupFetch()
    renderCreatePage()

    const source = await screen.findByLabelText('Data source')
    await screen.findByRole('option', { name: 'Warehouse' })
    fireEvent.change(source, { target: { value: 'ds-1' } })
    await screen.findByLabelText('Table')

    fireEvent.change(await screen.findByLabelText('SQL base query'), {
      target: { value: 'SELECT name FROM events WHERE ok' },
    })
    expect(screen.queryByLabelText('Table')).toBeNull()
  })

  it('folds every optional setting under a closed Advanced', async () => {
    setupFetch()
    renderCreatePage()

    const advanced = await screen.findByRole('button', { name: 'Advanced' })
    expect(advanced).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('button', { name: /Limits/ })).toBeNull()

    fireEvent.click(advanced)
    expect(advanced).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('button', { name: /Limits/ })).toBeInTheDocument()
  })
})
