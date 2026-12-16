---
title: Evaluate detector changes
---

Compare two **trusted local commits** on the same frozen inputs. Keep the
customer data outside the repository. The command runs each commit's Python
code in a separate process with the current backend dependencies. It ignores
uncommitted edits, requires no service or credentials, and prints one JSON
report with full commit IDs. It does not sandbox untrusted code.

From the repository root, prepare the backend with `cd backend` and
`uv sync --extra dev`. Run the following from `backend/` on a contributor
machine. Supply any combination of the three sources. For a release decision
use all three and record any gaps.

```bash
candidate=$(git rev-parse --short=8 HEAD)
base=$(git rev-parse --short=8 origin/main)
.venv/bin/python -m scripts.detector_eval --base "$base" --candidate "$candidate" \
  --nab "$HOME/eval/nab" --interval 6h --split dev \
  --verdicts "$HOME/eval/verdicts.json" --history "$HOME/eval/history.json" \
  --replay "$HOME/eval/${candidate}_vs_${base}_mec50" \
  --budget 600 > "$HOME/eval/$candidate.json"
```

Check the exit status before using the report. The default 600-second budget
covers both revisions. A timeout fails the run without publishing partial
scores. Input parsing and replay aggregation are checked on completion.
Start with a small fixed subset. Run full replays separately on a larger machine.
For a local test without customer data or network access run
`uv run python -m unittest discover -s scripts/detector_eval -t .`.

## Labelled signals

Save `tripl verdicts export --project SLUG --json` to the verdicts file.
Provide dense, chronological histories for the same project in a JSON array.
Each entry uses the export's scope type, ref and scan ID (null when absent).
The first value belongs to the start timestamp. For example:

```json
[{
  "scope_type": "event", "scope_ref": "example", "scan_config_id": null,
  "start": "2026-01-01T00:00:00Z", "interval_seconds": 3600,
  "count": [100, 103, 101, 100, 104, 100, 98, 102, 1200],
  "fractional": false
}]
```

Supply real observations with explicit offsets. Set `fractional` for continuous
metrics. Leave out series with collection gaps until you can reconstruct the
history. Truncated exports, duplicates, unmatched buckets and labels with fewer
than seven prior points fail the run. Provide at least three weeks of prior data
for weekly seasonality where possible. Old scores may be null and are ignored.

The alert target groups `real_issue` and `tracking_bug`. The quiet target groups
`expected` and `false_positive`. This differs from the in-app verdict summary,
which uses only real issues and false positives. **Recall here is conditional
on reviewed signals**. An incident that nobody labelled cannot enter this score.

## Public holdout

Use [NAB at ea702d75](https://github.com/numenta/NAB/tree/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140)
or a subset with the same paths. Keep `labels/combined_labels.json` and
the original CSVs under `data/`. For a small first run, copy only
`data/realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv` and
`data/artificialWithAnomaly/art_daily_flatmiddle.csv` plus the labels.
The following commands score the checked-out commit against three fixed
references. Supply a different trusted `--base` for a detector change.

```bash
.venv/bin/python -m scripts.detector_eval --base HEAD --nab "$HOME/eval/nab" \
  --interval 6h --split dev > "$HOME/eval/dev.json"
.venv/bin/python -m scripts.detector_eval --base HEAD --nab "$HOME/eval/nab" \
  --interval 6h --split holdout > "$HOME/eval/holdout.json"
```

Choose the change on development data, then evaluate once on the frozen
holdout defined in `scripts/detector_eval/grid.py`. Entire series stay
together. Related metrics across the split can still share seasonal patterns.
Reserve fresh data for future changes informed by these results.

- Choose `15m`, `1h` (default), or `6h`. Short steps cost more model fits.
  The six-hour run is a coarse screen and can average away short incidents.
- Naive NAB times are UTC. Use complete UTC buckets, summing Twitter volumes
  and NYC taxi counts and averaging other measurements. Map the original
  anomaly time into its containing bucket. Each series starts with seven
  unscored buckets. Check `included` and `excluded`. Irregular grids,
  incompatible intervals, lost labels and collisions exclude the series.
  Missing annotations fail the run.
- Each scan marks the first appearance of any previously unseen anomaly
  timestamp, even if a trend is anchored in an older bucket. A row reappearing
  at the same timestamp gets no second credit. Consecutive positive scans
  form one alert episode.
- Match each episode onset to the oldest unmatched event whose bucket
  closed at that scan or up to 60 minutes earlier. At six-hour resolution
  only the labelled bucket qualifies. Unmatched onsets count as false alerts
  against these labels. This differs from NAB's official window score.
  `median_delay_minutes` includes the wait from the original annotation to
  bucket close. `median_bucket_lag_minutes` counts only time after that close.
  `truncated_windows` counts labels missing a possible later scan at the end.
- Read `nab.models.all`, `counts` and `continuous` separately. The rolling
  reference uses the last 7–14 points. Seasonal MAD uses 3–7 prior days at
  the same UTC time, with the rolling reference during warm-up. The experimental
  weekly MAD variant switches to the same weekday and UTC slot after three
  weeks, using up to seven previous weeks. All references use a
  four-sigma threshold and noise floors. Each model reports point scores
  and incident scores, including unmatched episodes per observed series-week.
  The top-level point scores compare positive scans with labelled buckets.

### Checking which incidents changed

For each cohort, `paired` compares the baseline commit with the candidate and
each reference. Match by series and original labelled bucket after the
one-to-one episode match. Check `baseline_only` for lost incidents and
`model_only` for gains even if recall is unchanged. The four counts including
`shared` and `neither` sum to the number of labels. Each disagreement uses
the zero-based index in `nab.included` and the bucket index within the
resampled series including warm-up.

`median_delta_minutes` is the median of model minus baseline delays on shared
events. Negative means earlier. With no shared events it is null. Compare
`earlier` and `later` too. Six-hour buckets allow only same-scan matches
under this window, so they cannot distinguish speed. Separate medians over
different sets of incidents cannot establish which model is faster.

## Reading the comparison

Both labelled sources score the newest bucket with no future data or settling
delay. Each scan loads the revision's required history plus a 30-bucket
evaluation window, with a rolling baseline of 14, minimum history 7, sigma 4
and minimum expected count 0. For reviewed signals an emitted row at the target timestamp counts
as an alert. The report keeps cohorts separate so a large public dataset
cannot outweigh a small reviewed set. Compare dataset fingerprints across runs.

Each source reports pooled confusion counts, precision and recall, with
candidate minus baseline deltas. Undefined ratios and their deltas are null.
For a class, compare its correct decision against all opposing labels, excluding
siblings with the same decision. For example, tracking-bug precision divides
alerted tracking bugs by those hits plus alerts on expected and false-positive
signals. Expected recall is the share of expected signals left quiet. The
detector predicts only alert or quiet.

## Replay stability

Pass one existing hourly replay output directory per threshold. The directory
name must match the candidate and baseline SHA prefixes as shown above.
Use the full-resolution series JSONs, excluding screening and detail files.
The legacy format has one file per series with `id`, `first_end`, `N` and
`scans`. Each scan has exclusive `end`, candidate rows `b` (bucket index
at position 0, kept flag at 5), baseline indices `m` and folded indices `f`.

Only supplied series count. A screening pass can select a tiny subset, and a
missing scan is interpreted as empty for both sides. For changes to primary
detection run the existing replay with `--no-probe` on all series to avoid
skipping baseline-only hits. Check coverage against the input manifest.
Head is the first eligible scan after two settling buckets. Review new and
lost heads separately. A flip counts a bucket once if its row disappears
within the 30-bucket window. A kept alert later folded by the filter is
observable only for the candidate. These counts measure stability, not truth.

Accept a new rule only with a measured precision or recall gain, no regression
in the other metric across evaluated cohorts, reviewed replay changes and a
one-sentence explanation for users. Treat missing evidence or a synthetic
example alone as insufficient.

## Full hourly replay

The optional offline bundle runs `python -m scripts.detector_eval.hourly`
inside a frozen copy of the detector and input manifest. Use separate
processes for scans. Set `--jobs` to fit CPU and memory. Run `--smoke` to
exercise each source using two hours in one series. Smoke results have a
separate cache and cannot enter the full report.

The full run visits every eligible hour in the public splits, then replays
the compact series at the two configured volume gates. A replay uses up to
504 hourly scans per series with 534 points of history including the last
30 hours and two settling buckets. The previous scan seeds visible anchors.
The MAD references use only earlier measurements for each eligible hour.
The hybrid variants take the union of MAD hits and newly visible Tripl
trend anchors. They approximate retaining trend alerts without simulating
the entire production alert delivery pipeline.

Each completed series is saved atomically. Rerunning the same bundle resumes
from completed series. The summary is refreshed after each cohort and
`complete.json` appears once all cohorts finish. Compare unmatched episodes,
recall and paired delays on labelled public series. On unlabelled replay
data, compare signal volume and overlap only. A flip counts a primary row
that disappears while still inside the evaluation window.

### Paired hourly checks

From the frozen hourly bundle, add the four modules `alternatives.py`,
`rescore.py`, `injections.py` and `stress.py` under `scripts/detector_eval/`.
Use the same Python environment as the original replay.

```bash
python -B -m scripts.detector_eval.rescore "results/${RUN_ID}"
python -B -m scripts.detector_eval.injections
python -B -m scripts.detector_eval.stress --jobs 4
```

The first command verifies the completed replay and scores rolling z,
seasonal CUSUM, EWMA and additive Holt–Winters on the same hours. The
second tests the references on paired original and perturbed counts.
The third includes Tripl and saves per-series checkpoints in `stress-v2/`.
Use `--smoke` to run one eligible series per cohort. Reuse checkpoints
only within the same frozen bundle, code and environment.

The intervention hour rotates through the last week. It must have at
least 50 observed events in the main cohort and one in the low-volume
cohort. Each scenario changes either one hour (triple or halve) or six
hours (zero or increase by half). A hit requires a positive decision at
an offset where the unchanged run was negative. Tripl gets its usual two
settling hours. Offsets measure eligible decisions, not delivery latency.
These synthetic tests do not establish precision on real incidents.

### Comparing detection at a common alert budget

From the backend directory, run the budget experiment against the complete
hourly bundle. The optional stress file is the JSON member from the paired
stress archive for that same bundle.

```bash
.venv/bin/python -m scripts.detector_eval.budget \
  "$BUNDLE/results/$RUN_ID" "$OUTPUT" --stress "$BUNDLE/stress-results.json"
```

The candidates are rolling z, additive 24-hour Holt–Winters, seasonal
CUSUM and a hybrid. The hybrid tests the absolute standardized
Holt–Winters forecast error against a threshold and accumulates signed
errors with a two-sided CUSUM (allowance 0.5, reset at 1.25 times the
threshold). For counts, two zeros following 24 positive hours whose
average reaches the volume gate also trigger a signal.

Thresholds are chosen on the development series alone. The three caps are
one and four unmatched episode starts per series-week and the observed
development count for the unchanged Tripl detector. For each cap, use the
closest count from below, breaking ties in favour of the higher threshold.
A missing configuration means no grid point met the cap. Recall plays no
role in selection. Reuse those thresholds on the reserved series and
the private replay. Achieved rates can differ on both. Prior experiments
have already inspected the reserved series, so results are exploratory.

The private report counts episodes on unchanged data and new responses to
paired interventions separately. With the stress file, lost and gained
counts compare intervention-level detections against Tripl. These counts
do not establish false-positive rates on unlabelled traffic.

### Independent hourly challenge

Run `bash run.sh` inside the independent v4 bundle. The frozen detector
and the four candidate thresholds come from the earlier four-episode
development cap. The reference detector keeps its original settings.
The bundle includes the unchanged [UCI Bike Sharing Dataset](https://archive.ics.uci.edu/dataset/275/bike+sharing+dataset)
by Hadi Fanaee-T and records its SHA-256 digest. The experiment uses the
local hourly grid and skips windows with missing observations. It samples
one eligible start per complete week where possible. The 48 six-hour
test windows are disjoint, but their 28-day histories can overlap.

The 144 generated series use 24 fixed seeds per profile. Profiles cover
flat, daily, weekly, growing, noisy and low-volume counts. Each intervention
starts from an unchanged history. Compare each decision with its original
at the same offset and exclude interventions with no effect after rounding.
The six control hours estimate background activity only. Tripl defers
emission by two hours. Compare decision offsets separately from wall time.
No natural incident labels are assumed.

### Comparing repeated zero counts

For the hourly count detector, compare the earliest newly visible anchor
at each scan against the unchanged control at that same offset. Keep the
set of previously visible anchors across every scan, including scans which
also triggered on the control. Otherwise one persistent signal can be
counted again once the control clears. For a fault starting on the hour,
decision offset zero is three hours from onset with two settling buckets.
A six-hour fault can therefore first be reported after recovery.

The additional silence check considers two through six consecutive zero
hours after a full day of positive counts. It needs uninterrupted coverage
back to the same hours a week earlier. Compare against totals over matching
hours on the previous seven days and express the total and its spread as
hourly averages. The existing volume and sigma thresholds still apply.
The regular phase and trend paths can flag a zero independently. A detector
signal alone cannot establish whether the cause was a collection issue.

### Noise and sustained partial declines

Run the diagnostic from the backend directory with
`uv run python -m scripts.detector_eval.sensitivity sensitivity.json`.
It evaluates the hourly phase calculation and the small-count test in
isolation. It does not fit MSTL, deduplicate alerts, or simulate delivery.
Use the paired full detector replay to confirm changes before rollout.

The pooled noise experiment estimates variability from week-over-week
moves in nearby hours. The supported variant additionally requires the
wider range to be represented on both sides of the forecast in prior
days. Both are offline references. Count control windows with any hit
separately from interventions with a new hit. Track losses as well as
gains relative to the original phase test.

For positive hourly counts, the small-count test compares the latest
six-hour sum with corresponding sums on fourteen previous days. It
requires complete coverage, checks both previous matching weekdays,
and scales down the reference if the preceding day was already quieter.
The expected hourly rate must be below 16 and meet the project volume
floor. At least four hours including the latest must be below expectation.
A trend row preserves the actual and expected hourly values. Its signed
score measures evidence across the window. Zero runs use the separate
silence check.

### Confirming moderate changes

From the backend directory, run the offline experiment with
`uv run python -m scripts.detector_eval.confirmation phase.json`.
Add `--bikes /path/to/bikes.zip` for the UCI windows. A separate run
with `--full` scores the latest eligible bucket using the complete detector
on twelve additional noisy series. It does not simulate alert routing or
count historical trend anchors.

An existing phase alert goes through immediately for a change of at least
50 percent from its forecast or a deviation of four pooled standard
deviations. Otherwise it needs a same-direction deviation of at least two
original standard deviations in the previous or next hour. Confirmation in
the following hour is recorded when it arrives. Pending alerts expire
after one hour. Trend and non-phase alerts bypass the wait.

For each policy, exclude same-direction hits already present in the clean
run at that offset. A gain or an earlier hit can therefore mean the
policy suppressed a control alert. Compare paired losses as well as total
hits. An alert confirmed after recovery does not count in the fault window.

### Replaying notification confirmation

From the backend directory, run the following against a completed hourly bundle
and the UCI Bike Sharing archive used by the independent challenge.

```bash
uv run python -m scripts.detector_eval.notification_replay \
  /path/to/bundle/results/RUN_ID notifications.json --jobs 4
uv run python -m scripts.detector_eval.notification_faults \
  /path/to/bikes.zip faults.json --scenario partial --jobs 4
```

The first command verifies the bundle and reuses the archived point hits at
the latest settled hour. It rebuilds seasonal bands with the working detector
and calls the production notification policy. The archive omits historical
band revisions. Add `--audit` to refit MSTL at held hits and their potential
confirmation hours. Neither mode searches for new hits outside the archive.
The model assumes one immediate rule per series, both directions, successful
delivery and no prior cooldown. A 24-hour cooldown starts at the simulated
send hour. Counts omit trend-only alerts, destination grouping and real rule
filters. A run groups consecutive flagged hours regardless of direction.
A pending final hour contributes no send inside the observation window.

The second command refits the full detector by default. It compares each
injected window to its unchanged counterpart, removing same-hour background
drops separately for each policy. An alert arriving after recovery counts as
a miss during the incident. Use `--fast` only for screening without MSTL.
The six-hour outage fills the evaluation horizon, so late alerts after that
scenario are unobserved.
