import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MutationCache, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { toast } from 'sonner'

import { surfaceMutationError } from '@/lib/errorFeedback'
import { projectKey, projectsKey } from '@/lib/queryKeys'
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

describe('PlanCsvImportDialog — a second pick and the answer', () => {
  function previewNaming(name: string): PlanCsvPreview {
    return { ...PREVIEW, changes: [{ line: 2, kind: 'event', action: 'create', name, detail: '' }] }
  }

  it('ignores the preview of a file picked before the current one', async () => {
    const answers: ((response: Response) => void)[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(
      () => new Promise<Response>((resolve) => { answers.push(resolve) }),
    )
    renderDialog()
    pickFile('first\n')
    await waitFor(() => expect(answers).toHaveLength(1))
    pickFile('second\n')
    await waitFor(() => expect(answers).toHaveLength(2))

    await act(async () => { at(answers, 1)(jsonResponse(previewNaming('from_second'))) })
    expect(await screen.findByText('from_second')).toBeInTheDocument()
    await act(async () => { at(answers, 0)(jsonResponse(previewNaming('from_first'))) })
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })

    expect(screen.getByText('from_second')).toBeInTheDocument()
    expect(screen.queryByText('from_first')).not.toBeInTheDocument()
  })

  it('refreshes both project reads the counts come from', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => jsonResponse(PREVIEW))
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    queryClient.setQueryData(projectKey('demo'), {})
    queryClient.setQueryData(projectsKey(), [])
    render(
      <QueryClientProvider client={queryClient}>
        <PlanCsvImportDialog slug="demo" branchId={null} open onOpenChange={vi.fn()} />
      </QueryClientProvider>,
    )
    pickFile('event,event_type\n')
    await screen.findByTestId('plan-csv-counts')
    fireEvent.click(screen.getByRole('button', { name: 'Apply import' }))

    await waitFor(() => expect(queryClient.getQueryState(projectsKey())?.isInvalidated).toBe(true))
    expect(queryClient.getQueryState(projectKey('demo'))?.isInvalidated).toBe(true)
  })

  it('lists two changes that share a kind and a name', async () => {
    const twin = { kind: 'event', action: 'create', name: 'open', detail: '' } as const
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      jsonResponse({ ...PREVIEW, changes: [{ ...twin, line: 2 }, { ...twin, line: 3 }] }),
    )
    renderDialog()
    pickFile('event,event_type\n')
    // A duplicate React key would fail the test through console.error.
    expect(await screen.findAllByText('open')).toHaveLength(2)
  })

  it('stays open while the import runs, so its refusal is still said', async () => {
    let refuse: (response: Response) => void = () => {}
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input instanceof Request ? input.url : input)
      return url.endsWith('/preview')
        ? jsonResponse(PREVIEW)
        : new Promise<Response>((resolve) => { refuse = resolve })
    })
    const onOpenChange = renderDialog()
    pickFile('event,event_type\n')
    await screen.findByTestId('plan-csv-counts')
    fireEvent.click(screen.getByRole('button', { name: 'Apply import' }))
    await screen.findByRole('button', { name: 'Importing…' })

    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(onOpenChange).not.toHaveBeenCalled()

    await act(async () => { refuse(jsonResponse({ detail: 'Refused.' }, 422)) })
    expect(await screen.findByRole('alert')).toHaveTextContent('Refused.')
  })

  it.each(['preview', 'apply'])('reports a refused %s in the dialog only', async (step) => {
    const toastError = vi.spyOn(toast, 'error')
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input instanceof Request ? input.url : input)
      return step === 'preview' || !url.endsWith('/preview')
        ? jsonResponse({ detail: 'Refused.' }, 422)
        : jsonResponse(PREVIEW)
    })
    const queryClient = new QueryClient({
      mutationCache: new MutationCache({ onError: surfaceMutationError }),
    })
    render(
      <QueryClientProvider client={queryClient}>
        <PlanCsvImportDialog slug="demo" branchId={null} open onOpenChange={vi.fn()} />
      </QueryClientProvider>,
    )
    pickFile('event,event_type\n')
    if (step === 'apply') {
      await screen.findByTestId('plan-csv-counts')
      fireEvent.click(screen.getByRole('button', { name: 'Apply import' }))
    }
    expect(await screen.findByRole('alert')).toHaveTextContent('Refused.')
    expect(toastError).not.toHaveBeenCalled()
  })
})
