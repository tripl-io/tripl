import { cn } from '@/lib/utils'
import type { DataSource } from '@/types'
import { dbTypeLabel } from '@/types'
import { Button } from '@/components/ui/button'
import { IconButton } from '@/components/ui/icon-button'
import { UsedByScans } from '@/components/data-sources/used-by-scans'
import { DataSourceFreshnessChip } from '@/components/data-sources/data-source-freshness'
import { DbTypePreviewChip } from '@/components/data-sources/db-type-preview'
import { DemoSourceBadge } from '@/demo/capabilityBadges'
import { isDemoSource } from '@/components/onboarding-utils'
import { SrcIcon } from '@/pages/settings/scans/scanLayout'
import { Chip } from '@/components/primitives/chip'
import {
  CheckCircle2,
  Clock,
  Lock,
  Pencil,
  Plug,
  Trash2,
  XCircle,
} from 'lucide-react'
import { dataSourceHealthLexeme, dataSourceLastSeenAt } from '@/lib/statusLexicon'
import { formatDate, formatRelativeTime } from '@/lib/datetime'
import { isHealthCheckStale } from './dataSourceFormHelpers'

export function DataSourceCard({
  ds,
  testing,
  canManage,
  onTest,
  onEdit,
  onDelete,
  deleteError,
}: {
  ds: DataSource
  testing: boolean
  canManage: boolean
  onTest: () => void
  onEdit: () => void
  onDelete: () => void
  /** Why the last delete of this source failed, shown on the card itself. */
  deleteError?: string
}) {
  const lastTestAt = ds.last_test_at
  const lastSeenAt = dataSourceLastSeenAt(ds)
  const stale = isHealthCheckStale(ds)
  // Canonical {label, tone} from the status lexicon: a failed test reads red
  // (an error — matching the inline failure banner below), a stale "healthy"
  // check reads amber. Keeps this card in step with the overview list.
  const health = dataSourceHealthLexeme(ds.last_test_status, stale)
  const statusTone = health.tone
  const statusLabel = health.label
  // One health indicator and one type marker per card. A card used
  // to carry a dot, a health chip AND the last-test row (three health
  // markers), plus a "synthetic" type chip next to the Synthetic badge. The
  // last-test row now leads with the health word; the chip only stands in
  // when there is no row (an untested source).
  const hasTestRow = !!(ds.last_test_status && ds.last_test_message)
  // A failed test or a stale "healthy" check reads "Re-test" on the footer's
  // one Test button. The banner used to repeat Re-test and Edit connection
  // above the same footer's Test and Edit.
  const needsRecovery = stale || ds.last_test_status === 'failed'
  // BigQuery has no port (the adapter deletes it) and no username, so the usual
  // host:port/database summary would print a meaningless ":8123". It is a
  // project and a dataset.
  const isBigQuery = ds.db_type === 'bigquery'
  // Databricks and Snowflake are always port 443, so the summary is the
  // workspace (account) and catalog (database).
  const isDatabricks = ds.db_type === 'databricks'
  const isSnowflake = ds.db_type === 'snowflake'
  // Athena likewise: the host is the AWS region, the database a Glue database,
  // and the "username" an access key ID, which is not shown as a chip.
  const isAthena = ds.db_type === 'athena'
  // Non-owners get the connection redacted server-side, so
  // host/port/database_name arrive blank and this summary would render as a
  // bare ":0/". Keyed off the payload rather than the viewer's
  // role on purpose: the response is the ground truth for what we were allowed
  // to see, so this stays correct if the redaction rule changes.
  const connectionRedacted = !ds.host
  const connectionLabel =
    isBigQuery || isDatabricks || isSnowflake || isAthena
      ? `${ds.host}/${ds.database_name}`
      : `${ds.host}:${ds.port}/${ds.database_name}`
  const secretLabel = isBigQuery
    ? 'Service account key set'
    : isDatabricks
      ? 'Token set'
      : isSnowflake
        ? 'Password or key set'
        : isAthena
          ? 'Secret access key set'
          : 'Password set'

  return (
    // A card in the page, on the page's surface: --bg-elevated is for
    // floating layers now. The one card radius.
    <div
      className="flex flex-col overflow-hidden rounded-card border border-border bg-surface transition-colors hover:border-[var(--border-strong)]"
    >
      <div className="flex items-start gap-3 p-3.5">
        {/* The warehouse glyph the Scans pages use for this source, not the
            first two letters of its type ("SY", "CL"), which meant nothing.
            The type itself is named in the chip row below. */}
        <SrcIcon dbType={ds.db_type} size={36} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="truncate text-body font-semibold">{ds.name}</span>
          </div>
          {/* A demo warehouse's address is the server's, not the row's: the
              summary read "synthetic:0/synthetic". */}
          {!connectionRedacted && !isDemoSource(ds) && (
            <div
              className="mono mt-0.5 truncate text-caption text-fg-tertiary"
              title={connectionLabel}
            >
              {connectionLabel}
            </div>
          )}
        </div>
        {ds.password_set && (
          <span title={secretLabel} className="text-fg-tertiary">
            <Lock className="h-3.5 w-3.5" />
          </span>
        )}
      </div>

      <div
        className="flex flex-wrap items-center gap-1.5 border-t px-3.5 py-2.5 border-border-subtle"
      >
        {!hasTestRow && (
          <Chip tone={statusTone} size="xs">
            {statusLabel}
          </Chip>
        )}
        {/* The warehouse by name ("ClickHouse"), not its wire id. */}
        {isDemoSource(ds) ? <DemoSourceBadge source={ds} /> : (
          // Not when the card is already titled with the engine's name.
          dbTypeLabel(ds.db_type).toLowerCase() !== ds.name.trim().toLowerCase() && (
            <Chip size="xs">{dbTypeLabel(ds.db_type)}</Chip>
          )
        )}
        <DbTypePreviewChip dbType={ds.db_type} />
        {/* A late source or an overdue scan reading it (F16, #269). */}
        <DataSourceFreshnessChip ds={ds} />
        {ds.username && !isAthena && <Chip size="xs">{ds.username}</Chip>}
        {/* A demo source's timeout is the server's, not the row's, so it shows none. */}
        {ds.timeout_seconds != null && !isDemoSource(ds) && (
          <Chip size="xs">timeout {ds.timeout_seconds}s</Chip>
        )}
        {/* What reads this source, each scan a link to its page, so the
            delete's reach shows before its confirm. */}
        <UsedByScans ds={ds} />
        <div className="flex-1" />
        {/* A relative time is not code: sans + tabular digits. */}
        {/* Labelled: two bare relative times on one card (this and the last
            test's) could not be told apart. */}
        <span className="tnum text-micro text-fg-tertiary">
          Edited {formatRelativeTime(ds.updated_at)}
        </span>
      </div>

      {hasTestRow && (
        <div
          className={cn(
            'border-t border-border-subtle text-caption',
            stale
              ? 'bg-warning-soft text-warning'
              : ds.last_test_status === 'success'
                ? 'bg-success-soft text-success'
                : 'bg-danger-soft text-danger',
          )}
        >
          <div className="flex items-center gap-1.5 px-3.5 py-2">
            {stale ? (
              <Clock className="h-3 w-3 shrink-0" />
            ) : ds.last_test_status === 'success' ? (
              <CheckCircle2 className="h-3 w-3 shrink-0" />
            ) : (
              <XCircle className="h-3 w-3 shrink-0" />
            )}
            <span className="shrink-0 font-semibold">{statusLabel}</span>
            <span aria-hidden="true">·</span>
            <span className="truncate" title={stale ? ds.last_test_message ?? undefined : undefined}>
              {stale && lastSeenAt ? `Last tested or scanned ${formatDate(new Date(lastSeenAt).toISOString())}` : ds.last_test_message}
            </span>
            {lastTestAt && (
              <span
                className="tnum ml-auto shrink-0 text-micro text-fg-tertiary"
              >
                {stale ? 're-test to confirm' : `Tested ${formatRelativeTime(lastTestAt)}`}
              </span>
            )}
          </div>
        </div>
      )}

      {deleteError && (
        <p
          role="alert"
          className="border-t px-3.5 py-2 text-caption border-border-subtle text-danger bg-danger-soft"
        >
          Could not delete {ds.name}: {deleteError}
        </p>
      )}

      {canManage && (
        <div
          className="flex items-center gap-1 border-t px-2.5 py-2 border-border-subtle bg-bg-sunken"
        >
          <Button variant="ghost" size="sm" className="max-sm:h-10" onClick={onTest} disabled={testing}>
            <Plug className="h-3 w-3" />
            {testing ? 'Testing…' : needsRecovery ? 'Re-test' : 'Test'}
          </Button>
          <Button variant="ghost" size="sm" className="max-sm:h-10" onClick={onEdit}>
            <Pencil className="h-3 w-3" />
            Edit
          </Button>
          <div className="flex-1" />
          <IconButton
            variant="ghost"
            className="text-fg-tertiary hover:text-destructive max-sm:size-10"
            onClick={onDelete}
            label={`Delete data source ${ds.name}`}
          >
            <Trash2 aria-hidden="true" className="h-3.5 w-3.5" />
          </IconButton>
        </div>
      )}
    </div>
  )
}
