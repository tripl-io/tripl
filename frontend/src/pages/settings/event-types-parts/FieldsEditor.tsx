import { Fragment, useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Check,
  ChevronDown,
  ChevronUp,
  Network,
  Pencil,
  Plus,
  Trash2,
} from 'lucide-react'
import { Panel } from '@/components/settings/kit'
import { fieldsApi } from '@/api/fields'
import type { EventType, FieldDefinition } from '@/types'
import { useConfirm } from '@/hooks/useConfirm'
import { ConfirmImpactMessage } from '@/components/dependencies/ImpactNotice'
import { UsedByBody } from '@/components/dependencies/UsedBySection'
import { Button } from '@/components/ui/button'
import { IconButton } from '@/components/ui/icon-button'
import { Table, TableBody, TableCell, TableHeader, TableRow } from '@/components/ui/table'
import { Chip } from '@/components/primitives/chip'
import { SensitivityChip } from '@/components/primitives/sensitivity-chip'
import { countOf } from '@/lib/plural'
import { getErrorMessage } from '@/lib/utils'
import { eventTypesKey, projectEventTypesKey } from '@/lib/queryKeys'
import { SILENT_ERROR_META } from '@/lib/errorFeedback'
import { useCanWriteProject } from '@/lib/permissions'
import {
  ROW_ICON_CLASS,
  ROW_ICON_DANGER_CLASS,
  draftContract,
  fieldContractRules,
  type FieldDraft,
} from './eventTypeHelpers'
import { ListRow, Td, Th } from './EventTypeFormPrimitives'
import { FieldEditPage } from './FieldEditPage'

// ─────────────────────────── Fields editor ───────────────────────────

export function FieldsEditor({
  slug,
  eventType,
  branchId,
  onEditingChange,
  otherUnsaved = false,
}: {
  slug: string
  eventType: EventType
  branchId: string | null
  /**
   * Told when the field page opens and closes, so the page around it can put
   * its other cards away: one title and one Save in view.
   */
  onEditingChange?: (editing: boolean) => void
  /**
   * A draft elsewhere on the page. The field page's guard is the only one
   * mounted while it is open, so it has to cover that draft too.
   */
  otherUnsaved?: boolean
}) {
  const qc = useQueryClient()
  const canWrite = useCanWriteProject()
  // editing view-state: null = list, 'new' = add subpage, field = edit subpage.
  const [editing, setEditing] = useState<FieldDefinition | 'new' | null>(null)
  const isEditing = editing !== null
  useEffect(() => {
    onEditingChange?.(isEditing)
  }, [isEditing, onEditingChange])
  const { confirm, dialog } = useConfirm()

  const sortedFields = [...eventType.field_definitions].sort((a, b) => a.order - b.order)
  const invalidate = () => qc.invalidateQueries({ queryKey: projectEventTypesKey(slug) })

  // Create and update render their error on the field page (`error` below).
  const createMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: (draft: FieldDraft) =>
      fieldsApi.create(
        slug,
        eventType.id,
        {
          name: draft.name.trim(),
          display_name: draft.display_name.trim() || draft.name.trim(),
          field_type: draft.field_type,
          is_required: draft.is_required,
          description: draft.description,
          ...(draft.field_type === 'enum' && draft.enum_options.length > 0
            ? { enum_options: draft.enum_options }
            : {}),
          order: sortedFields.length,
          sensitivity: draft.sensitivity,
          ...draftContract(draft),
        },
        branchId,
      ),
    onSuccess: () => {
      invalidate()
      setEditing(null)
    },
  })

  const updateMut = useMutation({
    meta: SILENT_ERROR_META,
    mutationFn: ({ id, draft }: { id: string; draft: FieldDraft }) =>
      fieldsApi.update(
        slug,
        eventType.id,
        id,
        {
          display_name: draft.display_name.trim() || draft.name,
          field_type: draft.field_type as FieldDefinition['field_type'],
          is_required: draft.is_required,
          description: draft.description,
          enum_options: draft.field_type === 'enum' ? draft.enum_options : null,
          sensitivity: draft.sensitivity,
          ...draftContract(draft),
        },
        branchId,
      ),
    onSuccess: () => {
      invalidate()
      setEditing(null)
    },
  })

  // Applied to the cached list at once, so the row moves with the click instead
  // of after a full refetch; a refusal puts the server's order back.
  const reorderMut = useMutation({
    // Its error is rendered above the table.
    meta: SILENT_ERROR_META,
    mutationFn: (fieldIds: string[]) => fieldsApi.reorder(slug, eventType.id, fieldIds, branchId),
    onMutate: async (fieldIds: string[]) => {
      const key = eventTypesKey(slug, branchId)
      await qc.cancelQueries({ queryKey: key })
      const orderOf = new Map(fieldIds.map((id, order) => [id, order]))
      qc.setQueryData<EventType[]>(key, (types) =>
        types?.map((et) =>
          et.id !== eventType.id
            ? et
            : {
                ...et,
                field_definitions: et.field_definitions.map((f) => ({
                  ...f,
                  order: orderOf.get(f.id) ?? f.order,
                })),
              },
        ),
      )
    },
    onSettled: invalidate,
  })
  // Said aloud after a move, because the row jumping is only visible.
  const [moveAnnouncement, setMoveAnnouncement] = useState('')
  // After a move to the top or bottom the pressed button turns disabled and
  // focus would fall to <body>; this names the button that takes it instead.
  const [focusRequest, setFocusRequest] = useState<{ fieldId: string; button: 'up' | 'down' } | null>(null)
  // Fields whose "Used by" row is open (#257). Any member may open one.
  const [usedByOpen, setUsedByOpen] = useState<ReadonlySet<string>>(() => new Set())
  const toggleUsedBy = (fieldId: string) =>
    setUsedByOpen((current) => {
      const next = new Set(current)
      if (next.has(fieldId)) next.delete(fieldId)
      else next.add(fieldId)
      return next
    })

  const deleteMut = useMutation({
    // Its error is rendered above the table.
    meta: SILENT_ERROR_META,
    mutationFn: (id: string) => fieldsApi.del(slug, eventType.id, id, branchId),
    onSuccess: invalidate,
  })

  const handleDelete = async (f: FieldDefinition) => {
    // Drop the previous failure first: a stale 409 next to a different field's
    // confirmation reads as if THAT delete had failed.
    deleteMut.reset()
    const ok = await confirm({
      title: 'Delete field',
      // What reads the field — metrics, relations, variable bindings, SQL that
      // may name it — listed under the question; a warning, never a block (#257).
      message: (
        <ConfirmImpactMessage
          message={`Delete "${f.display_name}" from ${eventType.display_name}?`}
          slug={slug}
          branchId={branchId}
          changes={[{ kind: 'field', id: f.id, change: 'delete' }]}
        />
      ),
      confirmLabel: 'Delete',
      variant: 'danger',
    })
    if (ok) deleteMut.mutate(f.id)
  }

  const moveField = (idx: number, direction: -1 | 1) => {
    // Ignored rather than disabled while a move is in flight: disabling every
    // move button took focus away from the one just pressed.
    if (reorderMut.isPending) return
    const newIdx = idx + direction
    if (newIdx < 0 || newIdx >= sortedFields.length) return
    const reordered = [...sortedFields]
    const [moved] = reordered.splice(idx, 1)
    if (!moved) return
    reordered.splice(newIdx, 0, moved)
    reorderMut.reset()
    reorderMut.mutate(reordered.map((f) => f.id))
    setMoveAnnouncement(`${moved.name} moved to position ${newIdx + 1} of ${sortedFields.length}`)
    if (newIdx === 0) setFocusRequest({ fieldId: moved.id, button: 'down' })
    else if (newIdx === sortedFields.length - 1) setFocusRequest({ fieldId: moved.id, button: 'up' })
    else setFocusRequest(null)
  }

  // A refusal belongs to the form that got it: it must not show on another
  // field, or hide that field's own error.
  const openEditor = (next: FieldDefinition | 'new' | null) => {
    createMut.reset()
    updateMut.reset()
    setEditing(next)
  }

  if (editing) {
    const field = editing === 'new' ? null : editing
    const pending = createMut.isPending || updateMut.isPending
    const error = createMut.isError
      ? getErrorMessage(createMut.error)
      : updateMut.isError
        ? getErrorMessage(updateMut.error)
        : null
    return (
      <FieldEditPage
        field={field}
        pending={pending}
        error={error}
        otherUnsaved={otherUnsaved}
        onCancel={() => openEditor(null)}
        onSubmit={(draft) => {
          if (field) updateMut.mutate({ id: field.id, draft })
          else createMut.mutate(draft)
        }}
      />
    )
  }

  return (
    <Panel
      className="mb-3"
      title="Fields"
      subtitle={`${sortedFields.length} field definitions applied to every ${eventType.display_name.toLowerCase()} event.`}
      right={
        canWrite && (
          <Button variant="outline" size="sm" onClick={() => openEditor('new')}>
            <Plus className="size-3" />
            New field
          </Button>
        )
      }
    >
      {dialog}
      {/* Without this the backend's 409 (deleting a field a scan's event name
          format builds event names from) is invisible: the row simply stays and
          the operator has no idea why. The backend sends a plain
          string detail, which api/client.ts puts straight into ApiError.message,
          so it renders verbatim — it already names the scan and the one edit
          that unblocks the delete.

          Verbatim deliberately: rewriting the wording here means
          matching backend prose, which fails OPEN the first time the backend
          rewords — the old string on screen and nothing to notice. The web UI's
          nouns are enforced where the sentence is written instead, by backend
          test_name_format_conflict_vocabulary, since scan-docs-agreement.test.ts
          reads frontend sources and cannot see a string built in Python. */}
      {deleteMut.isError && (
        <div role="alert" className="px-4 py-2 text-body-sm text-destructive">
          {getErrorMessage(deleteMut.error)}
        </div>
      )}
      {reorderMut.isError && (
        <div role="alert" className="px-4 py-2 text-body-sm text-destructive">
          Could not reorder fields: {getErrorMessage(reorderMut.error)}
        </div>
      )}
      <p aria-live="polite" className="sr-only">
        {moveAnnouncement}
      </p>
      {sortedFields.length === 0 ? (
        <p className="px-4 py-3.5 text-body-sm text-fg-tertiary">
          No fields defined yet.
        </p>
      ) : (
        // Display, Sensitivity and Contract are hidden below `md`: on a phone the
        // name, type and required flag are what identify a field, and the
        // row's actions must stay reachable.
        <Table scroll={false} aria-label={`${eventType.display_name} fields`}>
          <TableHeader>
            <TableRow className="bg-bg-sunken">
              <Th className="w-[34px]"><span className="sr-only">Order</span></Th>
              <Th>Name</Th>
              <Th wideOnly>Display</Th>
              <Th>Type</Th>
              <Th wideOnly>Sensitivity</Th>
              <Th>Required</Th>
              <Th wideOnly>Contract</Th>
              <Th className="w-24"><span className="sr-only">Actions</span></Th>
            </TableRow>
          </TableHeader>
          <TableBody>
            {sortedFields.map((f, idx) => (
              <Fragment key={f.id}>
              <FieldRow
                field={f}
                isFirst={idx === 0}
                isLast={idx === sortedFields.length - 1}
                focusButton={focusRequest?.fieldId === f.id ? focusRequest.button : null}
                onFocused={() => setFocusRequest(null)}
                canWrite={canWrite}
                onMoveUp={() => moveField(idx, -1)}
                onMoveDown={() => moveField(idx, 1)}
                onEdit={() => openEditor(f)}
                onDelete={() => handleDelete(f)}
                usedByOpen={usedByOpen.has(f.id)}
                usedByRegion={`field-used-by-${f.id}`}
                onToggleUsedBy={() => toggleUsedBy(f.id)}
              />
              {usedByOpen.has(f.id) && (
                <TableRow>
                  <TableCell
                    id={`field-used-by-${f.id}`}
                    colSpan={8}
                    className="bg-bg-sunken px-4 py-3"
                  >
                    <UsedByBody
                      slug={slug}
                      entity={{ kind: 'field', id: f.id }}
                      branchId={branchId}
                      headingLevel={4}
                    />
                  </TableCell>
                </TableRow>
              )}
              </Fragment>
            ))}
          </TableBody>
        </Table>
      )}
    </Panel>
  )
}

interface FieldRowProps {
  field: FieldDefinition
  isFirst: boolean
  isLast: boolean
  /** Which move button should take focus after this row moved, if any. */
  focusButton: 'up' | 'down' | null
  onFocused: () => void
  /** False for a read-only visitor: the row is information, not a way in. */
  canWrite: boolean
  onMoveUp: () => void
  onMoveDown: () => void
  onEdit: () => void
  onDelete: () => void
  /** Whether the field's "Used by" row is open below it (#257). */
  usedByOpen: boolean
  /** The id of that row, for `aria-controls`. */
  usedByRegion: string
  onToggleUsedBy: () => void
}

function FieldRow({
  field,
  isFirst,
  isLast,
  focusButton,
  onFocused,
  canWrite,
  onMoveUp,
  onMoveDown,
  onEdit,
  onDelete,
  usedByOpen,
  usedByRegion,
  onToggleUsedBy,
}: FieldRowProps) {
  const contractRules = fieldContractRules(field)
  const upRef = useRef<HTMLButtonElement>(null)
  const downRef = useRef<HTMLButtonElement>(null)
  // The move just put this row at an edge, so the button that was pressed is
  // now disabled; hand focus to the one that still works.
  useEffect(() => {
    if (!focusButton) return
    const target = focusButton === 'up' ? upRef.current : downRef.current
    if (target && !target.disabled) {
      target.focus()
      onFocused()
    }
  }, [focusButton, isFirst, isLast, onFocused])
  return (
    <ListRow>
      <Td className="pr-0">
        {canWrite && <div className="flex flex-col gap-px">
          <IconButton ref={upRef} label={`Move ${field.name} up`} className={ROW_ICON_CLASS} disabled={isFirst} onClick={onMoveUp}>
            <ChevronUp className="size-3" />
          </IconButton>
          <IconButton ref={downRef} label={`Move ${field.name} down`} className={ROW_ICON_CLASS} disabled={isLast} onClick={onMoveDown}>
            <ChevronDown className="size-3" />
          </IconButton>
        </div>}
      </Td>
      <Td>
        {/* The way into the editor is this button, not a `role="button"` row
            wrapped around the move, edit and delete buttons. */}
        {canWrite ? (
          <button
            type="button"
            onClick={onEdit}
            className="mono text-left text-body-sm hover:underline"
          >
            {field.name}
          </button>
        ) : (
          <span className="mono text-body-sm">{field.name}</span>
        )}
      </Td>
      <Td wideOnly>
        <span className="text-body-sm text-fg-secondary">
          {field.display_name}
        </span>
      </Td>
      <Td>
        <Chip variant="outline" size="xs">
          {field.field_type}
        </Chip>
        {field.field_type === 'enum' && field.enum_options && (
          <span className="ml-1 text-micro text-fg-tertiary">
            ({field.enum_options.length})
          </span>
        )}
      </Td>
      <Td wideOnly>
        <SensitivityChip value={field.sensitivity} />
      </Td>
      <Td>
        {field.is_required ? (
          <Check className="size-3.5 text-success" />
        ) : (
          <span className="text-fg-tertiary">—</span>
        )}
      </Td>
      <Td wideOnly>
        {contractRules.length > 0 ? (
          <Chip variant="outline" size="xs" title={contractRules.join('\n')}>
            {countOf(contractRules.length, 'rule', 'rules')}
          </Chip>
        ) : (
          <span className="text-fg-tertiary">—</span>
        )}
      </Td>
      <Td>
        <div className="flex justify-end gap-0.5">
          <IconButton
            label={`What uses ${field.name}`}
            tooltip="Used by"
            className={ROW_ICON_CLASS}
            aria-expanded={usedByOpen}
            aria-controls={usedByOpen ? usedByRegion : undefined}
            onClick={onToggleUsedBy}
          >
            <Network className="size-3.5" />
          </IconButton>
          {canWrite && <>
          <IconButton label={`Edit field ${field.name}`} tooltip="Edit field" className={ROW_ICON_CLASS} onClick={onEdit}>
            <Pencil className="size-3.5" />
          </IconButton>
          <IconButton label={`Delete field ${field.name}`} tooltip="Delete field" className={ROW_ICON_DANGER_CLASS} onClick={onDelete}>
            <Trash2 className="size-3.5" />
          </IconButton>
          </>}
        </div>
      </Td>
    </ListRow>
  )
}
