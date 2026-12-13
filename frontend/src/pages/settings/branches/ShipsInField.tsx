import { useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import { planBranchesApi } from '@/api/planBranches'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useCanWriteProject } from '@/lib/permissions'
import { planBranchDetailKey, planBranchesKey, releasesKey } from '@/lib/queryKeys'
import type { PlanBranchSummary } from '@/types'

/**
 * The version a branch ships in, declared by hand on the branch.
 *
 * Editable on a merged branch too (the one write a merged branch keeps, since
 * a release is often decided after the merge); read-only once closed.
 */
export function ShipsInField({ slug, branch }: { slug: string; branch: PlanBranchSummary }) {
  const canWrite = useCanWriteProject()
  const qc = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (editing) inputRef.current?.focus()
  }, [editing])
  const current = branch.target_version ?? ''
  const editable = canWrite && branch.status !== 'closed' && branch.kind !== 'main'

  const save = useMutation({
    mutationFn: (value: string | null) => planBranchesApi.setTargetVersion(slug, branch.id, value),
    onSuccess: (res) => {
      setEditing(false)
      if (res.warning) toast.warning(res.warning)
      void qc.invalidateQueries({ queryKey: planBranchDetailKey(slug, branch.id) })
      void qc.invalidateQueries({ queryKey: planBranchesKey(slug) })
      void qc.invalidateQueries({ queryKey: releasesKey(slug) })
    },
  })

  if (editing) {
    return (
      <form
        className="flex flex-wrap items-center gap-2 border-t px-4 py-2.5 border-border-subtle"
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate(draft.trim() === '' ? null : draft.trim())
        }}
      >
        <label htmlFor="ships-in-input" className="text-caption text-fg-secondary">
          Ships in
        </label>
        <Input
          id="ships-in-input"
          className="h-8 max-w-48"
          value={draft}
          maxLength={500}
          placeholder="e.g. 6.21.0"
          onChange={(e) => setDraft(e.target.value)}
          ref={inputRef}
        />
        <Button type="submit" size="sm" disabled={save.isPending}>
          Save
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(false)}>
          Cancel
        </Button>
      </form>
    )
  }

  if (!current && !editable) return null

  return (
    <div className="flex flex-wrap items-center gap-2 border-t px-4 py-2.5 text-caption border-border-subtle">
      <span className="text-fg-secondary">Ships in</span>
      {current ? (
        <span className="mono text-fg">{current}</span>
      ) : (
        <span className="text-fg-tertiary">not set</span>
      )}
      {editable ? (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          onClick={() => {
            setDraft(current)
            setEditing(true)
          }}
        >
          {current ? 'Edit' : 'Set version'}
        </Button>
      ) : null}
    </div>
  )
}
