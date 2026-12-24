import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { expect, vi } from 'vitest'
import { MetricForm } from '@/pages/metrics/MetricForm'
import type { DataSource, EventListItem, MetricDefinitionDetailResponse } from '@/types'

export const DATA_SOURCES = [
  { id: 'ds-1', name: 'Warehouse' },
] as unknown as DataSource[]

export const DS_SCHEMA = {
  tables: [
    {
      name: 'events',
      columns: [
        { name: 'bucket', data_type: 'timestamptz' },
        { name: 'value', data_type: 'numeric' },
        { name: 'platform', data_type: 'text' },
        { name: 'country', data_type: 'text' },
        { name: 'app_version', data_type: 'text' },
      ],
    },
  ],
}

export const EVENTS = [
  { id: 'ev-1', name: 'checkout:start' },
  { id: 'ev-2', name: 'checkout:done' },
] as unknown as EventListItem[]

export const EVENT_TYPES = [
  { id: 'event-type-1', name: 'signup', display_name: 'Signup' },
  { id: 'event-type-2', name: 'purchase', display_name: 'Purchase' },
]

export const FACT_TABLES = {
  total: 2,
  items: [
    { id: 'ft-1', display_name: 'Orders', name: 'orders' },
    { id: 'ft-2', display_name: 'Sessions', name: 'sessions' },
  ],
}

export const FACT_TABLE_DETAIL = {
  id: 'ft-1',
  name: 'orders',
  display_name: 'Orders',
  columns: [
    { name: 'amount', type: 'number' },
    { name: 'user_id', type: 'string' },
  ],
  identifier_columns: ['user_id'],
  row_filters: [{ name: 'completed', sql: 'status = $1' }],
}

export const EDIT_METRIC = {
  id: 'metric-1',
  project_id: 'p-1',
  kind: 'sql',
  name: 'order_count',
  display_name: 'Order count',
  description: 'Orders per hour',
  status: 'active',
  unit: null,
  color: '#6366f1',
  anomaly_detection_enabled: true,
  breakdown_columns: [],
  app_version_column: null,
  platform_column: null,
  data_source_id: 'ds-1',
  interval: '1h',
  replay_chunk_interval: '1h',
  aggregation: 'count',
  composition: null,
  numerator_event_id: null,
  denominator_event_id: null,
  reviewed: false,
  order: 0,
  config: {
    metric_sql: 'SELECT bucket, count(*) AS value FROM events GROUP BY 1',
    time_column: 'bucket',
  },
  created_at: '2026-06-01T00:00:00Z',
  updated_at: '2026-06-20T00:00:00Z',
} as unknown as MetricDefinitionDetailResponse

export function makeQueryWrapper(queryClient: QueryClient) {
  return function wrapper({ children }: { children: ReactNode }) {
    return createElement(QueryClientProvider, { client: queryClient }, children)
  }
}

/** The bare form outside a page: it links out (e.g. "Add events" when the
 * project tracks none), so it needs the router the app always gives it. */
export function makeFormWrapper(queryClient: QueryClient) {
  const wrapper = makeQueryWrapper(queryClient)
  return function formWrapper({ children }: { children: ReactNode }) {
    return wrapper({ children: createElement(MemoryRouter, null, children) })
  }
}

/**
 * Render the form. A new metric starts on "From tracked events"; most
 * of these cases exercise the SQL kind, so a create form switches to Custom
 * SQL first unless `pickSql` is false (which keeps the form pristine).
 */
export function renderMetricForm(
  queryClient: QueryClient,
  metric: MetricDefinitionDetailResponse | null = null,
  dataSources: DataSource[] = DATA_SOURCES,
  { pickSql = true }: { pickSql?: boolean } = {},
) {
  const onClose = vi.fn()
  render(
    createElement(MetricForm, {
      slug: 'demo',
      metric,
      dataSources,
      onClose,
    }),
    { wrapper: makeFormWrapper(queryClient) },
  )
  if (!metric && pickSql) fireEvent.click(screen.getByRole('radio', { name: /Custom SQL/ }))
  return { onClose }
}

/** Wait until a picker offers `value`, then pick it. */
export async function pickOption(selectId: string, value: string) {
  await waitFor(() =>
    expect(document.querySelector(`#${selectId} option[value="${value}"]`)).not.toBeNull(),
  )
  fireEvent.change(document.getElementById(selectId)!, { target: { value } })
}

/** The option list an event combobox (EventRefPicker) controls, once it is open. */
export async function eventListbox(input: HTMLElement) {
  return waitFor(() => {
    const listbox = document.getElementById(input.getAttribute('aria-controls') ?? '')
    expect(listbox).not.toBeNull()
    return listbox!
  })
}

/** Open an event combobox, wait until it offers `name`, then click that row. */
export async function pickEvent(inputId: string, name: string | RegExp) {
  const input = document.getElementById(inputId)!
  act(() => input.focus())
  // Focus opens it the first time; after an earlier pick focus stays put, and a click reopens it.
  fireEvent.click(input)
  const listbox = await eventListbox(input)
  fireEvent.click(await within(listbox).findByRole('option', { name }))
}

export async function openAddFilterMenu() {
  fireEvent.keyDown(screen.getByRole('button', { name: 'Add filter' }), { key: 'Enter' })
  return screen.findByRole('menu')
}

/** Open the collapsed "Breakdowns and dimensions" section. */
export function showDimensions() {
  const trigger = screen.getByRole('button', { name: /Breakdowns and dimensions/ })
  if (trigger.getAttribute('aria-expanded') !== 'true') fireEvent.click(trigger)
}

export function submit() {
  fireEvent.click(screen.getByRole('button', { name: /Create metric|Save metric/ }))
}

/** Confirm the "hasn't previewed" ask a new SQL metric gets on create. */
export async function createAnyway() {
  const dialog = await screen.findByRole('alertdialog')
  fireEvent.click(within(dialog).getByRole('button', { name: 'Create anyway' }))
}
