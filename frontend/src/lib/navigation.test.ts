import { describe, expect, it } from 'vitest'
import type { ProjectSummary } from '@/types'
import { resolveTitleFromPath } from '@/hooks/useDocumentTitle'
import {
  buildNavGroups,
  getAlertingPath,
  projectHomePath,
  resolveActivityTargetPath,
  legacySettingsRedirectPath,
  navGroupPlace,
  resolveNavLocation,
  switchProjectPath,
} from './navigation'

/**
 * A project summary with every counter quiet, so each test states only the
 * counters it is actually about. Written as a factory rather than a literal per
 * test because the badges are bound to a growing struct — `open_incident_count`
 * is the eighth field to arrive — and a repeated literal makes
 * every addition a seven-place edit that hides which number a test cares about.
 */
function projectSummary(overrides: Partial<ProjectSummary> = {}): ProjectSummary {
  return {
    event_type_count: 6,
    event_count: 2483,
    active_event_count: 2483,
    implemented_event_count: 100,
    review_pending_event_count: 8,
    archived_event_count: 12,
    variable_count: 40,
    scan_count: 5,
    alert_destination_count: 2,
    alert_rule_count: 0,
    monitoring_signal_count: 0,
    firing_monitor_count: 0,
    open_incident_count: 0,
    failing_scan_config_count: 0,
    latest_scan_job: null,
    latest_signal: null,
    ...overrides,
  }
}

describe('buildNavGroups', () => {
  it('puts five main pages first, and folds the rest under More in Plan, Quality and Admin', () => {
    const groups = buildNavGroups('demo', undefined)
    expect(groups.map((g) => [g.id, g.label, g.more ?? false])).toEqual([
      ['main', '', false],
      ['plan', 'Plan', true],
      ['checks', 'Quality', true],
      ['admin', 'Admin', true],
    ])
    expect(groups[0]!.items.map((i) => i.label)).toEqual(['Home', 'Events', 'Alerts', 'Scans', 'Reconciliation'])
    // Reconciliation left Quality for the main menu; Anomalies stayed.
    expect(groups.find((g) => g.id === 'checks')!.items.map((i) => i.id)).not.toContain('reconciliation')
    expect(groups.find((g) => g.id === 'checks')!.items.map((i) => i.id)).toContain('anomalies')
  })

  it('keeps every page it had: the fold moves rows, it removes none', () => {
    const ids = buildNavGroups('demo', undefined).flatMap((g) => g.items.map((i) => i.id))
    expect([...ids].sort()).toEqual([
      'alerting', 'annotations', 'anomalies', 'audit', 'branches', 'coverage', 'docs',
      'duplicates', 'event-types', 'events', 'history', 'metrics', 'overview',
      'reconciliation', 'relations', 'scans', 'schema', 'variables',
    ])
  })

  it('says where a group sits the way a newcomer finds it', () => {
    const groups = buildNavGroups('demo', undefined)
    expect(groups.map(navGroupPlace)).toEqual([null, 'More › Plan', 'More › Quality', 'More › Admin'])
  })

  it('maps each item to its first-class route for the active slug', () => {
    const groups = buildNavGroups('demo', undefined)
    const hrefs = Object.fromEntries(
      groups.flatMap((g) => g.items).map((i) => [i.id, i.href]),
    )
    expect(hrefs).toMatchObject({
      events: '/p/demo/events',
      'event-types': '/p/demo/event-types',
      schema: '/p/demo/meta-fields',
      branches: '/p/demo/branches',
      history: '/p/demo/history',
      metrics: '/p/demo/metrics',
      anomalies: '/p/demo/anomalies',
      alerting: '/p/demo/alerting',
      reconciliation: '/p/demo/reconciliation',
      coverage: '/p/demo/coverage',
      // Scans is a top-level operational surface, not a settings tab.
      scans: '/p/demo/scans',
      audit: '/p/demo/audit',
    })
  })

  it('names Home, Alerts, Scans and Meta fields for what they are, at their old addresses', () => {
    const items = buildNavGroups('demo', undefined).flatMap((g) => g.items)
    expect(items.find((i) => i.id === 'overview')).toMatchObject({ label: 'Home', href: '/p/demo/overview' })
    expect(items.find((i) => i.id === 'alerting')).toMatchObject({ label: 'Alerts', href: '/p/demo/alerting' })
    expect(items.find((i) => i.id === 'scans')).toMatchObject({ label: 'Scans', href: '/p/demo/scans' })
    expect(items.find((i) => i.id === 'schema')!.label).toBe('Meta fields')
  })

  it('derives counts from the project summary', () => {
    const items = buildNavGroups('demo', projectSummary()).flatMap((g) => g.items)
    expect(items.find((i) => i.id === 'events')!.count).toBe('2.5k')
    expect(items.find((i) => i.id === 'variables')!.count).toBe('40')
  })

  it('has no Monitors item: rules are an Alerting section, not a nav peer', () => {
    // The item rendered the same AlertRule rows the Alerting page owned, under a
    // second noun, and badged `firing_monitor_count` beside Anomalies' signal
    // count and Alerting's incident count — three danger badges in one group for
    // one event. It is now a section of Alerting.
    const items = buildNavGroups('demo', projectSummary()).flatMap((g) => g.items)
    expect(items.find((i) => i.id === 'monitoring')).toBeUndefined()
    expect(items.map((i) => i.label)).not.toContain('Monitors')
  })

  it('leaves exactly two badged backlogs, not three', () => {
    // A firing rule already reaches the sidebar through the incident it opens,
    // so `firing_monitor_count` is deliberately unread — the firing/warning/
    // healthy rollup lives on the Monitors section, against the rules it counts.
    const summary = projectSummary({
      monitoring_signal_count: 9,
      firing_monitor_count: 3,
      open_incident_count: 52,
    })
    const badged = buildNavGroups('demo', summary)
      .flatMap((g) => g.items)
      .filter((i) => i.tone !== undefined)
    expect(badged.map((i) => i.id).sort()).toEqual(['alerting', 'anomalies'])
    // Only the open-incident backlog is an unacknowledged alert.
    expect(badged.filter((i) => i.urgent).map((i) => i.id)).toEqual(['alerting'])
  })

  it('binds the Anomalies badge to the open-signal count', () => {
    // Anomalies lists the raw open-signal population, so its badge uses
    // monitoring_signal_count — never the firing-rule count, which is a
    // different question answered on the Alerting page.
    const summary = projectSummary({ monitoring_signal_count: 9, firing_monitor_count: 3 })
    const anomalies = buildNavGroups('demo', summary)
      .flatMap((g) => g.items)
      .find((i) => i.id === 'anomalies')!
    expect(anomalies.count).toBe('9')
    // Signals are information; the danger tone is kept for Alerting's
    // incidents, the work somebody owes (#240).
    expect(anomalies.tone).toBe('warning')
  })

  it('omits the Anomalies badge when no signals are open', () => {
    const withZero = buildNavGroups('demo', projectSummary()).flatMap((g) => g.items)
    const withoutSummary = buildNavGroups('demo', undefined).flatMap((g) => g.items)
    for (const items of [withZero, withoutSummary]) {
      const anomalies = items.find((i) => i.id === 'anomalies')!
      expect(anomalies.count).toBeUndefined()
      expect(anomalies.tone).toBeUndefined()
    }
  })

  it('binds the Alerting badge to the open-incident count, never the destination count', () => {
    // The production numbers that exposed this: one telegram destination, 52
    // incidents awaiting triage. The badge read "Alerting 1", untoned, directly
    // under "Anomalies 68" in danger — so the one surface carrying a real queue
    // looked like the quietest thing in the group. Destinations are
    // configuration, not work.
    const summary = projectSummary({
      alert_destination_count: 1,
      open_incident_count: 52,
      monitoring_signal_count: 68,
    })
    const alerting = buildNavGroups('demo', summary)
      .flatMap((g) => g.items)
      .find((i) => i.id === 'alerting')!
    expect(alerting.count).toBe('52')
    expect(alerting.tone).toBe('danger')
    expect(alerting.count).not.toBe('1')
  })

  it('omits the Alerting badge when the inbox is clear, even with destinations configured', () => {
    // Nothing to triage → no count and no tone, rather than a "0" badge or a
    // badge that quietly falls back to counting destinations again.
    const summary = projectSummary({ alert_destination_count: 3, open_incident_count: 0 })
    const withZero = buildNavGroups('demo', summary).flatMap((g) => g.items)
    const withoutSummary = buildNavGroups('demo', undefined).flatMap((g) => g.items)
    for (const items of [withZero, withoutSummary]) {
      const alerting = items.find((i) => i.id === 'alerting')!
      expect(alerting.count).toBeUndefined()
      expect(alerting.tone).toBeUndefined()
    }
  })

  it('tones both backlogs, keeping danger for the work Alerts owes (#240)', () => {
    // The original defect: Alerting was the only backlog surface in the
    // Observe group whose badge was untoned. Both stay toned, but no longer in
    // the same red — signals are information (warning), incidents are the work
    // somebody owes (danger), so a PM can tell which queue they owe.
    const summary = projectSummary({ monitoring_signal_count: 68, open_incident_count: 52 })
    const items = buildNavGroups('demo', summary).flatMap((g) => g.items)
    const anomalies = items.find((i) => i.id === 'anomalies')!
    const alerting = items.find((i) => i.id === 'alerting')!
    expect(anomalies.tone).toBe('warning')
    expect(alerting.tone).toBe('danger')
    expect(alerting.tone).not.toBe(anomalies.tone)
  })

  it('gives Plan history a home next to the branches it snapshots', () => {
    // The page was fully built and carried real revisions, but no nav item
    // matched it: zero inbound links across the whole product, nothing
    // highlighted in the sidebar while you stood on it, and the only way in was
    // typing the URL. It belongs beside Plan branches — a snapshot is what a
    // branch merge leaves behind.
    const plan = buildNavGroups('demo', undefined).find((g) => g.label === 'Plan')!
    const ids = plan.items.map((i) => i.id)
    expect(ids).toContain('history')
    expect(ids.indexOf('history')).toBe(ids.indexOf('branches') + 1)
    const history = plan.items.find((i) => i.id === 'history')!
    expect(history.match('/p/demo/history')).toBe(true)
    expect(history.match('/p/demo/history/rev-9')).toBe(true)
    // Its sibling must not swallow it, or the sidebar would highlight branches.
    expect(plan.items.find((i) => i.id === 'branches')!.match('/p/demo/history')).toBe(
      false,
    )
  })

  it('surfaces Properties and Relations as Plan nav items (M6)', () => {
    const items = buildNavGroups('demo', undefined)
      .filter((g) => g.label === 'Plan')
      .flatMap((g) => g.items)
    expect(items.find((i) => i.id === 'variables')!.href).toBe('/p/demo/variables')
    expect(items.find((i) => i.id === 'relations')!.href).toBe('/p/demo/relations')
  })

  it('flags open property drift on Properties beside its count (F23)', () => {
    const properties = (summary: ProjectSummary | undefined) =>
      buildNavGroups('demo', summary).flatMap((g) => g.items).find((i) => i.id === 'variables')!
    expect(properties(projectSummary()).attention).toBeUndefined()
    // An older server's summary has no such count: nothing to flag.
    expect(properties(projectSummary({ open_property_drift_count: undefined })).attention).toBeUndefined()
    expect(properties(projectSummary({ open_property_drift_count: 1 })).attention).toBe('1 open property drift')
    const flagged = properties(projectSummary({ open_property_drift_count: 3 }))
    expect(flagged.attention).toBe('3 open property drifts')
    // The count stays the property count; the drift is said beside it.
    expect(flagged.count).toBe('40')
    // Not folded into the Anomalies badge, which must equal that page.
    const anomalies = buildNavGroups('demo', projectSummary({ open_property_drift_count: 3 }))
      .flatMap((g) => g.items)
      .find((i) => i.id === 'anomalies')
    expect(anomalies?.count).toBeUndefined()
  })

  it('no longer exposes a standalone Fact tables nav item', () => {
    // Fact tables now live as a tab under Metrics, not as a top-level surface.
    const items = buildNavGroups('demo', undefined).flatMap((g) => g.items)
    expect(items.find((i) => i.id === 'fact-tables')).toBeUndefined()
    expect(items.some((i) => i.href.endsWith('/fact-tables'))).toBe(false)
  })

  it('keeps the Metrics nav item highlighted on the Fact tables tab', () => {
    // The metrics item matches /metrics*, so the Fact tables tab resolves to
    // "Quality › Metrics" rather than losing its breadcrumb.
    expect(resolveNavLocation('demo', '/p/demo/metrics/fact-tables')).toEqual({
      area: 'Quality',
      label: 'Metrics',
    })
  })

  it('activates Metrics — and not Anomalies — on the metric monitoring drilldown', () => {
    // /p/:slug/monitoring/metric/:id is the catalog-metric detail page
    // (getMetricMonitoringPath). Breadcrumbs read "Metrics › Detail", so the
    // sidebar must highlight Metrics; the blanket /monitoring prefix — carried
    // by the old Monitors item, now by Anomalies — used to win instead.
    const items = buildNavGroups('demo', undefined).flatMap((g) => g.items)
    const metrics = items.find((i) => i.id === 'metrics')!
    const anomalies = items.find((i) => i.id === 'anomalies')!
    const path = '/p/demo/monitoring/metric/9136d575'
    expect(metrics.match(path)).toBe(true)
    expect(anomalies.match(path)).toBe(false)
  })

  it('puts the event-type and project-total drilldowns on Anomalies', () => {
    // The catalog-metric (/monitoring/metric/) and catalog-event
    // (/monitoring/event/) drilldowns belong to Metrics and Events. What is left
    // is reached from a signal, so it belongs to Anomalies — it used to activate
    // "Monitors", a list of alert RULES these volume charts have nothing to do
    // with.
    const items = buildNavGroups('demo', undefined).flatMap((g) => g.items)
    const metrics = items.find((i) => i.id === 'metrics')!
    const events = items.find((i) => i.id === 'events')!
    const anomalies = items.find((i) => i.id === 'anomalies')!
    for (const path of [
      '/p/demo/monitoring/event-type/et-1',
      '/p/demo/monitoring/project-total/pt-1',
    ]) {
      expect(anomalies.match(path)).toBe(true)
      expect(metrics.match(path)).toBe(false)
      expect(events.match(path)).toBe(false)
    }
  })

  it('puts the detection settings on Anomalies, which is what they tune', () => {
    // /settings/monitoring decides what gets FLAGGED and notifies nobody, so it
    // never belonged with the rules that route the result.
    const items = buildNavGroups('demo', undefined).flatMap((g) => g.items)
    const anomalies = items.find((i) => i.id === 'anomalies')!
    const alerting = items.find((i) => i.id === 'alerting')!
    expect(anomalies.match('/p/demo/settings/monitoring')).toBe(true)
    expect(alerting.match('/p/demo/settings/monitoring')).toBe(false)
  })

  it('keeps the per-rule detail on Alerting, which owns rules', () => {
    const items = buildNavGroups('demo', undefined).flatMap((g) => g.items)
    const alerting = items.find((i) => i.id === 'alerting')!
    const anomalies = items.find((i) => i.id === 'anomalies')!
    expect(alerting.match('/p/demo/monitors/rule-1')).toBe(true)
    expect(anomalies.match('/p/demo/monitors/rule-1')).toBe(false)
  })

  it('activates Events — and not Anomalies — on the catalog-event monitoring drilldown', () => {
    // /p/:slug/monitoring/event/:id is the catalog-event detail page
    // (getMonitoringPath, scope_type 'event'), reached from the Events catalog.
    // Breadcrumbs read "Events › Detail", so the sidebar must highlight Events.
    const items = buildNavGroups('demo', undefined).flatMap((g) => g.items)
    const events = items.find((i) => i.id === 'events')!
    const anomalies = items.find((i) => i.id === 'anomalies')!
    const path = '/p/demo/monitoring/event/evt-1'
    expect(events.match(path)).toBe(true)
    expect(anomalies.match(path)).toBe(false)
    // Precision guard: the trailing slash means the event-type drilldown is NOT
    // swept into Events — it legitimately belongs to Anomalies.
    expect(events.match('/p/demo/monitoring/event-type/et-1')).toBe(false)
  })
})

describe('resolveNavLocation', () => {
  it.each([
    // The main pages sit under no heading.
    ['/p/demo/events', null, 'Events'],
    ['/p/demo', null, 'Events'],
    ['/p/demo/events/checkout', null, 'Events'],
    ['/p/demo/monitoring/event/evt-1', null, 'Events'],
    ['/p/demo/overview', null, 'Home'],
    ['/p/demo/event-types', 'Plan', 'Event types'],
    ['/p/demo/meta-fields', 'Plan', 'Meta fields'],
    ['/p/demo/branches', 'Plan', 'Plan branches'],
    ['/p/demo/history', 'Plan', 'Plan history'],
    // A rule's fired history is an Alerting surface; the detection settings are
    // an Anomalies one. Both used to read "Monitors".
    ['/p/demo/monitors/rule-1', null, 'Alerts'],
    ['/p/demo/metrics', 'Quality', 'Metrics'],
    ['/p/demo/anomalies', 'Quality', 'Anomalies'],
    ['/p/demo/alerting', null, 'Alerts'],
    ['/p/demo/reconciliation', null, 'Reconciliation'],
    ['/p/demo/duplicates', 'Quality', 'Duplicates'],
    ['/p/demo/coverage', 'Quality', 'Coverage'],
    ['/p/demo/scans', null, 'Scans'],
    ['/p/demo/scans/scan-1', null, 'Scans'],
    ['/p/demo/audit', 'Admin', 'Audit log'],
  ])('maps %s to %s › %s', (path, area, label) => {
    expect(resolveNavLocation('demo', path)).toEqual({ area, label })
  })

  it('names the sub-surface a nav item owns but is not', () => {
    // The detection settings stay ON Anomalies — that mapping is deliberate
    // and the sidebar highlights Anomalies here. What was missing is
    // the leaf: the crumb terminal read "Anomalies" in bold over a page headed
    // "Detection settings", so arriving from the Anomalies page's own link
    // showed no evidence you had navigated.
    expect(resolveNavLocation('demo', '/p/demo/settings/monitoring')).toEqual({
      area: 'Quality',
      label: 'Anomalies',
      leaf: 'Detection settings',
    })
  })

  it('names the leaf with the string the browser tab uses', () => {
    // Three surfaces name this one page — crumb, tab title and the page's own
    // H2 — and the defect was that all three disagreed. Pin the two this repo
    // can check against each other.
    const location = resolveNavLocation('demo', '/p/demo/settings/monitoring')!
    expect(location.leaf).toBe(resolveTitleFromPath('/p/demo/settings/monitoring').label)
  })

  it('leaves a nav item that IS the page without a leaf', () => {
    // A leaf on every non-exact match would put "Detail" or an event-type tab
    // name in the trail on routes that legitimately inherit their surface's
    // name, so only genuinely self-named sub-surfaces get one.
    for (const path of ['/p/demo/anomalies', '/p/demo/events/checkout', '/p/demo/scans/scan-1']) {
      expect(resolveNavLocation('demo', path)).not.toHaveProperty('leaf')
    }
  })

  it('returns null for routes outside the grouped nav (e.g. general settings)', () => {
    expect(resolveNavLocation('demo', '/p/demo/settings')).toBeNull()
    expect(resolveNavLocation('demo', '/p/demo/settings/general')).toBeNull()
  })

  it('still resolves an alerting deep link built by getAlertingPath', () => {
    // The deep link adds a path segment and a query string; the nav item matches
    // on a prefix, so the sidebar must not lose its highlight on it.
    const path = getAlertingPath('demo', { deliveryId: 'dlv-1' })
    expect(resolveNavLocation('demo', path)).toEqual({ area: null, label: 'Alerts' })
  })
})

describe('getAlertingPath', () => {
  it('is the plain page when no anchor is supplied', () => {
    expect(getAlertingPath('demo')).toBe('/p/demo/alerting')
    expect(getAlertingPath('demo', {})).toBe('/p/demo/alerting')
  })

  it('puts the delivery in the path segment the page reads it from', () => {
    expect(getAlertingPath('demo', { deliveryId: 'dlv-1' })).toBe(
      '/p/demo/alerting/dlv-1',
    )
  })

  it('carries the item and incident anchors as the query params the page parses', () => {
    // Same two names the alert MESSAGE uses (ALERT_AUDIT_ITEM_PARAM /
    // ALERT_INCIDENT_PARAM in worker/tasks/metrics/urls.py), so an in-app link
    // and a link out of someone's telegram history land on the same row.
    expect(
      getAlertingPath('demo', {
        deliveryId: 'dlv-1',
        itemAnchor: 'event:evt-1',
        incidentId: 'grp-1',
      }),
    ).toBe('/p/demo/alerting/dlv-1?item=event%3Aevt-1&incident=grp-1')
  })

  it('carries an incident with no delivery', () => {
    // The inbox card is addressable on its own; a caller holding only the
    // incident should not be forced back to the page index.
    expect(getAlertingPath('demo', { incidentId: 'grp-1' })).toBe(
      '/p/demo/alerting?incident=grp-1',
    )
  })

  it('drops anchors that are null rather than emitting empty params', () => {
    expect(
      getAlertingPath('demo', { deliveryId: null, itemAnchor: null, incidentId: null }),
    ).toBe('/p/demo/alerting')
  })
})

describe('resolveActivityTargetPath', () => {
  const alertRow = {
    id: 'alert-delivery:dlv-1',
    type: 'alert' as const,
    project_slug: 'demo',
    target_path: '/p/demo/alerting',
  }

  it('rebuilds the delivery deep link for an alert row', () => {
    // The backend sends the bare page, which drops the reader at the top of a
    // list of every delivery and every incident — strictly worse than the
    // telegram message the same delivery sent. The delivery id was never lost:
    // it is inside the row's own id.
    expect(resolveActivityTargetPath(alertRow)).toBe('/p/demo/alerting/dlv-1')
  })

  it('builds the link against the slug carried by the row itself', () => {
    // The workspace-wide feed mixes projects, so the slug has to come from the row.
    expect(resolveActivityTargetPath({ ...alertRow, project_slug: 'other' })).toBe(
      '/p/other/alerting/dlv-1',
    )
  })

  it('leaves every non-alert row on the path the backend sent', () => {
    // Guessing is how this defect started; only the alert rows are known to be
    // under-specified.
    for (const type of ['anomaly', 'scan', 'event'] as const) {
      expect(
        resolveActivityTargetPath({
          id: `${type}:1`,
          type,
          project_slug: 'demo',
          target_path: '/p/demo/anomalies',
        }),
      ).toBe('/p/demo/anomalies')
    }
  })

  it('keeps the backend path when an alert row is not shaped as expected', () => {
    // A differently-minted id, or a prefix with nothing after it, means we do not
    // actually know the delivery — fall back rather than build /alerting/.
    expect(
      resolveActivityTargetPath({ ...alertRow, id: 'alert:dlv-1' }),
    ).toBe('/p/demo/alerting')
    expect(
      resolveActivityTargetPath({ ...alertRow, id: 'alert-delivery:' }),
    ).toBe('/p/demo/alerting')
  })

  it('stays null when the backend sent no path and the row cannot be repaired', () => {
    expect(
      resolveActivityTargetPath({ ...alertRow, id: 'alert:dlv-1', target_path: null }),
    ).toBeNull()
  })
})

describe('legacySettingsRedirectPath', () => {
  it('sends every moved surface to its top-level route', () => {
    for (const tab of [
      'event-types',
      'meta-fields',
      'variables',
      'relations',
      'branches',
      'history',
      'alerting',
      'audit',
    ]) {
      expect(legacySettingsRedirectPath('demo', tab)).toBe(`/p/demo/${tab}`)
    }
  })

  it('keeps the item id, query string and hash of an old link', () => {
    // Alert messages sent before the move carry /settings/alerting/<delivery>
    // with ?item= and ?incident= anchors; losing them loses the row.
    expect(
      legacySettingsRedirectPath('demo', 'alerting', 'dlv-1', '?item=event:e1&incident=g1', '#top'),
    ).toBe('/p/demo/alerting/dlv-1?item=event:e1&incident=g1#top')
    expect(legacySettingsRedirectPath('demo', 'variables', undefined, '?focus=v-1')).toBe(
      '/p/demo/variables?focus=v-1',
    )
    expect(legacySettingsRedirectPath('demo', 'event-types', 'et-1', '?tab=settings')).toBe(
      '/p/demo/event-types/et-1?tab=settings',
    )
  })

  it('drops the item id for a surface that has no item route', () => {
    // /settings/history/<id> rendered History; /p/demo/history/<id> is NotFound.
    for (const tab of ['meta-fields', 'relations', 'history', 'audit']) {
      expect(legacySettingsRedirectPath('demo', tab, 'x-1', '?q=1')).toBe(`/p/demo/${tab}?q=1`)
    }
  })

  it('leaves the tabs that are still project settings alone', () => {
    expect(legacySettingsRedirectPath('demo', 'monitoring')).toBeNull()
    expect(legacySettingsRedirectPath('demo', 'general')).toBeNull()
    expect(legacySettingsRedirectPath('demo', 'nope')).toBeNull()
  })
})

describe('switchProjectPath', () => {
  it('keeps the surface when the new project has it', () => {
    expect(switchProjectPath('/p/a/anomalies', 'a', 'b')).toBe('/p/b/anomalies')
    expect(switchProjectPath('/p/a/metrics/fact-tables', 'a', 'b')).toBe('/p/b/metrics/fact-tables')
    expect(switchProjectPath('/p/a/alerting', 'a', 'b')).toBe('/p/b/alerting')
    expect(switchProjectPath('/p/a/settings/monitoring', 'a', 'b')).toBe('/p/b/settings/monitoring')
    // An old /settings/<surface> address lands on the surface's new home.
    expect(switchProjectPath('/p/a/settings/alerting', 'a', 'b')).toBe('/p/b/alerting')
  })

  it('drops everything that names a row of the old project', () => {
    expect(switchProjectPath('/p/a/events/web/evt-1', 'a', 'b')).toBe('/p/b/events')
    expect(switchProjectPath('/p/a/scans/scan-1', 'a', 'b')).toBe('/p/b/scans')
    expect(switchProjectPath('/p/a/branches/br-1', 'a', 'b')).toBe('/p/b/branches')
    expect(switchProjectPath('/p/a/variables/v-1', 'a', 'b')).toBe('/p/b/variables')
  })

  it('lands on the project home from anywhere else', () => {
    expect(switchProjectPath('/workspace', undefined, 'b')).toBe(projectHomePath('b'))
    expect(switchProjectPath('/p/a/monitoring/event/evt-1', 'a', 'b')).toBe('/p/b/overview')
    expect(switchProjectPath('/p/a', 'a', 'b')).toBe('/p/b/overview')
    expect(switchProjectPath('/p/ab/events', 'a', 'b')).toBe('/p/b/overview')
  })
})

