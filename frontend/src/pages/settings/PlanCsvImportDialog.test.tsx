import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { at } from '@/test/at'
import type { PlanCsvPreview } from '@/types/planImport'

import { PlanCsvImportDialog } from './PlanCsvImportDialog'
import { PLAN_CSV_COLUMNS, planCsvTemplate } from './planCsvTemplate'

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const PREVIEW: PlanCsvPreview = {
  rows: 3,
  changes: [
    { line: 2, kind: 'event_type', action: 'create', name: 'Screen', detail: '' },
    { line: 2, kind: 'event', action: 'create', name: 'signup_completed', detail: '' },
    { line: 3, kind: 'event', action: 'update', name: 'checkout_started', detail: 'description' },
    { line: 4, kind: 'property', action: 'skip', name: 'plan_id', detail: 'already in the tracking plan' },
  ],
  errors: [],
  counts: { create: 2, update: 1, skip: 1 },
  can_apply: true,
  applied: false,
}

function renderDialog(onOpenChange = vi.fn()) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <PlanCsvImportDialog slug="demo" branchId={null} open onOpenChange={onOpenChange} />
    </QueryClientProvider>,
  )
  return onOpenChange
}

function pickFile(text: string) {
  const file = new File([text], 'plan.csv', { type: 'text/csv' })
  fireEvent.change(screen.getByLabelText('CSV file'), { target: { files: [file] } })
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('PlanCsvImportDialog', () => {
  it('previews the file, lists what changes and applies it', async () => {
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async (input) => {
        const url = String(input instanceof Request ? input.url : input)
        return jsonResponse(
          url.endsWith('/preview') ? PREVIEW : { ...PREVIEW, applied: true, can_apply: false },
        )
      })
    const onOpenChange = renderDialog()
    pickFile('event,event_type\nsignup_completed,Screen\n')

    expect(await screen.findByTestId('plan-csv-counts')).toHaveTextContent(
      '3 rows: 2 to create, 1 to update, 1 already in the tracking plan.',
    )
    expect(screen.getByText('signup_completed')).toBeInTheDocument()
    expect(screen.getByText('checkout_started')).toBeInTheDocument()
    // Skipped rows are counted, not listed.
    expect(screen.queryByText('plan_id')).not.toBeInTheDocument()
    const [previewUrl, previewInit] = at(fetchMock.mock.calls, 0)
    expect(String(previewUrl)).toContain('/projects/demo/plan/import-csv/preview')
    expect(JSON.parse(String(previewInit?.body))).toEqual({
      csv: 'event,event_type\nsignup_completed,Screen\n',
    })

    fireEvent.click(screen.getByRole('button', { name: 'Apply import' }))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(String(at(fetchMock.mock.calls, 1)[0])).toMatch(/\/projects\/demo\/plan\/import-csv$/)
  })

  it('lists every row error with its line and keeps Apply disabled', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      jsonResponse({
        ...PREVIEW,
        errors: [
          { line: 3, message: 'The event name is empty.' },
          { line: 5, message: "No member of this organization has the email 'x@example.com'." },
        ],
        can_apply: false,
      }),
    )
    renderDialog()
    pickFile('event,event_type\n')

    expect(await screen.findByText('2 row errors. Fix them in the file and pick it again.')).toBeInTheDocument()
    expect(screen.getByText('Line 3:')).toBeInTheDocument()
    expect(screen.getByText('The event name is empty.')).toBeInTheDocument()
    expect(screen.getByText('Line 5:')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Apply import' })).toBeDisabled()
  })

  it('takes the same file again after it was fixed', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      jsonResponse({ ...PREVIEW, errors: [{ line: 3, message: 'The event name is empty.' }] }),
    )
    renderDialog()
    const input = screen.getByLabelText('CSV file')
    pickFile('event,event_type\n,Screen\n')
    await screen.findByText('1 row error. Fix it in the file and pick it again.')
    // A browser fires no change event for a file input that still holds the
    // same file, so the dialog gives a fresh, empty input after each pick.
    expect(screen.getByLabelText('CSV file')).not.toBe(input)
    pickFile('event,event_type\nfixed_event,Screen\n')
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
  })

  it('shows a refused file reason', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      jsonResponse({ detail: 'Line 1: Missing column(s): event_type.' }, 422),
    )
    renderDialog()
    pickFile('event\nsome_event\n')
    expect(await screen.findByText('Line 1: Missing column(s): event_type.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Apply import' })).toBeDisabled()
  })
})

describe('planCsvTemplate', () => {
  it('starts with the columns the import reads', () => {
    const [header, ...rows] = planCsvTemplate().trim().split('\n')
    expect(header).toBe(PLAN_CSV_COLUMNS.join(','))
    expect(rows.length).toBeGreaterThan(0)
    for (const row of rows) expect(row.split(',')).toHaveLength(PLAN_CSV_COLUMNS.length)
  })
})
