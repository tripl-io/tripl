---
title: Connect a GA4 or Firebase BigQuery export
sidebar_label: GA4 / Firebase export
sidebar_position: 14
description: Point tripl at the Google Analytics 4 or Firebase export in BigQuery with one flattening view, without scanning every day of history on every run.
---

# Connect a GA4 or Firebase BigQuery export

**You will:** create one view in your own BigQuery dataset that turns the GA4
(or Firebase) export into a plain table of events, then point a tripl scan at
that view.

**You need:** a GA4 property or Firebase project already linked to BigQuery, a
BigQuery data source in tripl (see [Connect your warehouse](./connect-your-warehouse.md)),
and a BigQuery identity of your own that can create views.

The export does not fit a scan as it is. Events live in one table per day, the
event time is an integer, and the properties sit in a repeated record. tripl
reads a table or a query, so the one view below does the reshaping once, in
BigQuery, and tripl never needs custom SQL beyond it.

:::caution Not run on a live BigQuery project yet
The SQL on this page is written from Google's documentation and has not been
executed against a real export. Before you rely on it, run each `CREATE VIEW`
statement and check with a dry run that a query on the view reads only the
recent daily tables. If something does not work, please
[open an issue](https://github.com/tripl-io/tripl/issues).
:::

## What the export looks like

Per Google's documentation of the
[GA4 BigQuery export](https://support.google.com/analytics/answer/7029846):

- One dataset per linked property, named `analytics_<property_id>`.
- `events_YYYYMMDD`: one table per day, created when **Daily** export is on.
- `events_intraday_YYYYMMDD`: today's events, filled continuously when
  **Streaming** export is on, and deleted once the matching `events_YYYYMMDD` is
  complete.
- `event_timestamp` is an integer in **microseconds** (UTC). `event_date` is a
  string `YYYYMMDD` in the app's registered time zone.
- `event_name` is a string. `event_params` and `user_properties` are repeated
  records: `ARRAY<STRUCT<key STRING, value STRUCT<string_value, int_value,
  double_value, float_value>>>`. Each parameter fills exactly one of the value
  fields; Google marks `float_value` as not currently in use.
- `device` and `geo` are plain structs (`device.category`, `geo.country`, ...)
  and `user_pseudo_id` is a string.

Two timing facts matter for monitoring:

- The daily table for a day usually lands in the afternoon of the **next** day
  in the property's time zone, and may be later. A scan that runs on the daily
  table sees yesterday, not the last hour.
- Daily tables are updated for up to three days after the event date, as late
  uploads arrive.

## Why a view, and what tripl cannot read natively

tripl wraps your base query as `(base_query) AS _src WHERE <time window>`. Two
consequences for GA4:

- **No `UNNEST` support.** tripl lists the leaves under a repeated field such as
  `event_params` in the schema, but refuses to select them, because they need
  `UNNEST`. See
  [warehouse parity, caveat 5](../develop/warehouse-parity.md). The view does the
  unnesting for it.
- **Date shards cannot be pruned by tripl.** The time filter tripl adds is a
  filter on the computed `event_time` column, so BigQuery still reads every
  table that `events_*` matches and only then drops rows. Only a
  `_TABLE_SUFFIX` condition written inside the view limits which daily tables are
  read.

:::danger A view on `events_*` without a `_TABLE_SUFFIX` filter scans every day
Every scan run, preview and collection reads the whole history of the export
and is billed for it, however short the scan lookback is. tripl's **Max billed
bytes** guard (default 100 GiB per query) refuses a query above the limit, but a
view under it is billed in full on every run. Keep the filter in the view.
:::

## 1. Create the view

Pick a dataset of your own for the view (here `tripl_views`; it must be in the
**same location** as the `analytics_<property_id>` dataset, because a view can
only read data in its own location). Replace `my-project` and
`analytics_123456789`, then run it in the BigQuery console:

```sql
CREATE OR REPLACE VIEW `my-project.tripl_views.ga4_events` AS
SELECT
  TIMESTAMP_MICROS(event_timestamp) AS event_time,
  event_name,
  user_pseudo_id,
  platform,
  device.category AS device_category,
  geo.country AS country,
  -- Chosen parameters as typed columns (optional, add your own):
  (SELECT p.value.string_value FROM UNNEST(event_params) AS p
    WHERE p.key = 'page_location') AS page_location,
  (SELECT p.value.int_value FROM UNNEST(event_params) AS p
    WHERE p.key = 'ga_session_id') AS ga_session_id,
  -- Every parameter in one JSON column, so tripl can discover them all:
  JSON_OBJECT(
    ARRAY(SELECT p.key FROM UNNEST(event_params) AS p WITH OFFSET AS o ORDER BY o),
    ARRAY(
      SELECT
        CASE
          WHEN p.value.string_value IS NOT NULL THEN TO_JSON(p.value.string_value)
          WHEN p.value.int_value IS NOT NULL THEN TO_JSON(p.value.int_value)
          WHEN p.value.double_value IS NOT NULL THEN TO_JSON(p.value.double_value)
        END
      FROM UNNEST(event_params) AS p WITH OFFSET AS o
      ORDER BY o
    )
  ) AS params
FROM `my-project.analytics_123456789.events_*`
WHERE _TABLE_SUFFIX BETWEEN
  FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY))
  AND FORMAT_DATE('%Y%m%d', CURRENT_DATE());
```

What it does:

- `event_time` is a `TIMESTAMP`, the type tripl buckets best. `event_name` is
  kept as it is.
- `params` is a `JSON` column holding every event parameter under its own key,
  with strings, integers and numbers kept as such. A parameter with no value
  becomes JSON `null`. tripl discovers the keys of a BigQuery `JSON` column and
  catalogues each one as a property. The typed columns above it are optional:
  use them for a few parameters you want as plain columns, for example as
  breakdowns.
- The `_TABLE_SUFFIX` condition keeps the last 7 days of daily tables. Because a
  daily table lands a day late and is updated for three more days, keep the
  window at least **scan lookback + 4 days**, and no larger than you need.
  Intraday tables are left out on purpose: their suffix starts with `intraday_`,
  which sorts after any date, so the `BETWEEN` excludes them.
- The view does not select `event_params` or `user_properties` themselves, so
  the repeated records never reach tripl. `user_properties` can be packed into a
  second JSON column in the same way if you need it.

Check the cost before pointing tripl at it. In the console, the query editor
shows the bytes a query would process, and
`SELECT * FROM my-project.tripl_views.ga4_events` should show about seven days
of data, not the whole export. `CURRENT_DATE()` is UTC. Google's wildcard-table
documentation says only a constant `_TABLE_SUFFIX` condition prunes tables; a
condition built from `CURRENT_DATE()` is normally folded to a constant, but the
dry run above is the check, not this page.

## 2. Give tripl access

The service account of the tripl data source needs:

- `roles/bigquery.jobUser` on the project, to run queries;
- `roles/bigquery.dataViewer` on the view's dataset (`tripl_views`);
- and either `roles/bigquery.dataViewer` on the `analytics_<property_id>`
  dataset too, or the view [authorized](https://cloud.google.com/bigquery/docs/authorized-views)
  on that dataset, so the view can read the export.

It never writes. Creating the view needs your own identity to have
`roles/bigquery.dataEditor` on `tripl_views` and read access to the export
dataset. Google's own setup of the export needs Owner on the project and
Editor on the property, which is a different, one-time step done by whoever
links GA4.

## 3. Set the data source and the scan

1. In **Settings → Data sources**, add (or edit) the **BigQuery** source. Set
   **Default dataset** to `tripl_views`, and set **Location** to the location of
   both datasets (for example `EU`, `US` or `europe-west1`). A query started in
   the wrong location fails; the location of a GA4 export is chosen once, when
   the property is linked.
2. Open **Scans → New scan**. Pick the data source and the view as the **Table**,
   so **Base query** reads `SELECT * FROM ga4_events` (the picker leaves the
   dataset out because it is the Default dataset).
3. Press **Load preview**. Under **How events are stored** choose **Event +
   properties**, with **Event column** `event_name` and **Properties column**
   `params`.
4. Choose `event_time` as the **Time column**. Keep **Limits → Lookback (hours)**
   well inside the view's window, for example 48 hours for the 7-day view.
5. Set the **Schedule** to **Every day**: the daily table lands in the
   afternoon, so more frequent runs mostly read the same finished days again.
   Press **Create scan** and **Run now**.

:::note Time zones and the newest day
tripl counts by UTC day, while GA4 daily tables follow the property's time
zone. For a property east of UTC, or when the export runs late, the newest
scored day can be incomplete and show a drop that goes away on the next run. Run
the scan late in the UTC day, and treat a drop on the newest day with care until
it is confirmed on a real property.
:::

The full walkthrough of the scan form is in
[Draft your tracking plan from a scan](./draft-your-plan-from-a-scan.md).

## Demo variant: Google's public sample dataset

:::note Demo only
This variant is for trying tripl on data nobody owns. It is not for a real
property. Dry-run it first and check the bytes it would process.
:::

`bigquery-public-data.ga4_obfuscated_sample_ecommerce` is a frozen export of
three months, 2020-11-01 to 2021-01-31
([Google's description](https://developers.google.com/analytics/bigquery/web-ecommerce-demo-dataset)).
A "last 7 days" filter would return nothing, so this view fixes the suffix to the
sample's last month and shifts every timestamp forward so the sample's last day
is today. A normal scan lookback then finds rows.

Public datasets of this kind sit in the `US` multi-region (confirm it in the
console), so the dataset for the view must be in `US` as well, and the tripl data
source **Location** must be `US`.

```sql
CREATE OR REPLACE VIEW `my-project.tripl_demo.ga4_sample_events` AS
SELECT
  TIMESTAMP_ADD(
    TIMESTAMP_MICROS(event_timestamp),
    INTERVAL DATE_DIFF(CURRENT_DATE(), DATE '2021-01-31', DAY) DAY
  ) AS event_time,
  event_name,
  user_pseudo_id,
  platform,
  device.category AS device_category,
  geo.country AS country,
  JSON_OBJECT(
    ARRAY(SELECT p.key FROM UNNEST(event_params) AS p WITH OFFSET AS o ORDER BY o),
    ARRAY(
      SELECT
        CASE
          WHEN p.value.string_value IS NOT NULL THEN TO_JSON(p.value.string_value)
          WHEN p.value.int_value IS NOT NULL THEN TO_JSON(p.value.int_value)
          WHEN p.value.double_value IS NOT NULL THEN TO_JSON(p.value.double_value)
        END
      FROM UNNEST(event_params) AS p WITH OFFSET AS o
      ORDER BY o
    )
  ) AS params
FROM `bigquery-public-data.ga4_obfuscated_sample_ecommerce.events_*`
WHERE _TABLE_SUFFIX BETWEEN '20210101' AND '20210131';
```

Use the same scan settings as above, with a lookback of 72 hours or more. Set
the source's **Default dataset** to `tripl_demo` (or type
``SELECT * FROM `my-project.tripl_demo.ga4_sample_events` `` as the **Base
query**), because the Table picker lists only the default dataset and the
allowlist. The
sample's last day maps to today, so events later in that day's clock time sit in
the future and appear on the next day.

## What is not supported natively

- **Reading `event_params` or `user_properties` directly.** The leaves are listed
  but cannot be selected; use the view.
- **Pruning date tables from the scan lookback.** Only the `_TABLE_SUFFIX`
  filter in the view does it.
- **The intraday table.** The view above reads daily tables only. Today's events
  are not visible until the daily table lands.
- **Several properties or several date windows in one scan.** Make one view per
  property.
- **A preset.** There is no GA4 preset in tripl: the view is the integration.

## Next

- [Connect your warehouse](./connect-your-warehouse.md): the data source form
  and its BigQuery fields.
- [Draft your tracking plan from a scan](./draft-your-plan-from-a-scan.md): what
  the scan creates.
- [Warehouse parity](../develop/warehouse-parity.md): what is proven on BigQuery
  and the nested-field limits.
