import { useId, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Download } from 'lucide-react'
import { toast } from 'sonner'

import { planImportApi } from '@/api/planImport'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { projectEventTypesKey, projectEventsKey, projectVariablesKey } from '@/lib/queryKeys'
import { getErrorMessage } from '@/lib/utils'
import { downloadCsv } from '@/pages/events/eventsCsv'
import type { PlanCsvChange, PlanCsvPreview } from '@/types/planImport'

import { PLAN_CSV_TEMPLATE_FILENAME, planCsvTemplate } from './planCsvTemplate'

const KIND_LABEL: Record<PlanCsvChange['kind'], string> = {
  event_type: 'Event type',
  event: 'Event',
  property: 'Property',
  event_property: 'Event property',
}

/**
 * Import an existing tracking plan from a CSV file (or a spreadsheet saved as
 * CSV): pick the file, read the preview of what would be created, updated or
 * skipped and every row error with its line, then apply it, all or nothing.
 */
export function PlanCsvImportDialog({
  slug,
  branchId,
  open,
  onOpenChange,
}: {
  slug: string
  branchId: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const inputId = useId()
  const queryClient = useQueryClient()
  const [file, setFile] = useState<{ name: string; text: string } | null>(null)
  const [preview, setPreview] = useState<PlanCsvPreview | null>(null)
  // A file input that still holds a file fires no change event when the same
  // file is picked again, so every pick gets a fresh input.
  const [inputKey, setInputKey] = useState(0)

  const previewMutation = useMutation({
    mutationFn: (text: string) => planImportApi.preview(slug, text, branchId),
    onSuccess: setPreview,
  })
  const applyMutation = useMutation({
    mutationFn: (text: string) => planImportApi.apply(slug, text, branchId),
    onSuccess: async (result) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: projectEventTypesKey(slug) }),
        queryClient.invalidateQueries({ queryKey: projectEventsKey(slug) }),
        queryClient.invalidateQueries({ queryKey: projectVariablesKey(slug) }),
      ])
      toast.success(
        `Imported: ${result.counts.create} created, ${result.counts.update} updated.`,
      )
      close()
    },
  })

  function reset() {
    setFile(null)
    setPreview(null)
    previewMutation.reset()
    applyMutation.reset()
  }

  function close() {
    reset()
    onOpenChange(false)
  }

  async function pick(picked: File | undefined) {
    reset()
    setInputKey((key) => key + 1)
    if (!picked) return
    const text = await picked.text()
    setFile({ name: picked.name, text })
    previewMutation.mutate(text)
  }

  const error = previewMutation.error ?? applyMutation.error
  const changes = preview?.changes.filter((change) => change.action !== 'skip') ?? []

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? onOpenChange(true) : close())}>
      <DialogContent className="max-h-[calc(100vh-2rem)] w-[calc(100vw-2rem)] max-w-3xl min-w-0 overflow-hidden">
        <DialogHeader className="pr-10 text-left">
          <DialogTitle>Import tracking plan from CSV</DialogTitle>
          <DialogDescription>
            One row per event, or per property of an event. Nothing is written until you apply,
            and a file with any error is not imported at all.
          </DialogDescription>
        </DialogHeader>

        <DialogBody className="min-w-0 space-y-3">
          <div className="flex flex-wrap items-center gap-3">
            <label htmlFor={inputId} className="text-body-sm font-medium">
              CSV file
            </label>
            <input
              key={inputKey}
              id={inputId}
              type="file"
              accept=".csv,text/csv,text/plain"
              className="text-body-sm"
              onChange={(e) => void pick(e.target.files?.[0])}
            />
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => downloadCsv(PLAN_CSV_TEMPLATE_FILENAME, planCsvTemplate())}
            >
              <Download className="size-3.5" />
              Download template CSV
            </Button>
          </div>

          {previewMutation.isPending && <p className="text-body-sm text-fg-subtle">Reading {file?.name}…</p>}
          {error && (
            <p role="alert" className="text-body-sm text-destructive">
              {getErrorMessage(error)}
            </p>
          )}

          {preview && (
            <div className="space-y-3">
              <p className="text-body-sm" data-testid="plan-csv-counts">
                {preview.rows} rows: {preview.counts.create} to create, {preview.counts.update} to
                update, {preview.counts.skip} already in the tracking plan.
              </p>

              {preview.errors.length > 0 && (
                <div role="alert" className="space-y-1">
                  <p className="text-body-sm font-medium text-destructive">
                    {preview.errors.length === 1
                      ? '1 row error. Fix it in the file and pick it again.'
                      : `${preview.errors.length} row errors. Fix them in the file and pick it again.`}
                  </p>
                  <ul className="max-h-40 list-none space-y-0.5 overflow-auto p-0 text-body-sm">
                    {preview.errors.map((rowError, index) => (
                      <li key={`${rowError.line}-${index}`}>
                        <span className="font-mono text-fg-subtle">Line {rowError.line}:</span>{' '}
                        {rowError.message}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {changes.length > 0 ? (
                <div className="max-h-72 overflow-auto">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Line</TableHead>
                        <TableHead>Change</TableHead>
                        <TableHead>What</TableHead>
                        <TableHead>Name</TableHead>
                        <TableHead>Detail</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {changes.map((change) => (
                        <TableRow key={`${change.kind}-${change.name}`}>
                          <TableCell className="font-mono">{change.line}</TableCell>
                          <TableCell>{change.action === 'create' ? 'Create' : 'Update'}</TableCell>
                          <TableCell>{KIND_LABEL[change.kind]}</TableCell>
                          <TableCell className="break-all font-mono">{change.name}</TableCell>
                          <TableCell>{change.detail}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              ) : (
                preview.errors.length === 0 && (
                  <p className="text-body-sm text-fg-subtle">
                    Everything in this file is already in the tracking plan.
                  </p>
                )
              )}
            </div>
          )}
        </DialogBody>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={close}>
            Cancel
          </Button>
          <Button
            type="button"
            disabled={!preview?.can_apply || !file || applyMutation.isPending}
            onClick={() => file && applyMutation.mutate(file.text)}
          >
            {applyMutation.isPending ? 'Importing…' : 'Apply import'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
