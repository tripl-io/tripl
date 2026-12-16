"""Binary alert scores. A verdict describes the label, never a detector output."""

from typing import Any

POSITIVE = {"real_issue", "tracking_bug", "anomaly"}
Scores = dict[str, int | float | None]


def _score(rows: list[tuple[str, bool]], label: str | None) -> Scores:
    # Within one verdict, compare to all opposing labels. Exclude its siblings
    # because the detector cannot tell a tracking bug from another real issue.
    positive = label is None or label in POSITIVE
    tp = fp = fn = tn = 0
    for actual, alert in rows:
        target = (actual in POSITIVE) == positive
        if target and label is not None and actual != label:
            continue
        predicted = alert == positive
        tp += target and predicted
        fp += not target and predicted
        fn += target and not predicted
        tn += not target and not predicted
    return dict(
        support=tp + fn,
        tp=tp,
        fp=fp,
        fn=fn,
        tn=tn,
        precision=tp / (tp + fp) if tp + fp else None,
        recall=tp / (tp + fn) if tp + fn else None,
    )


def _pair(base: Scores, candidate: Scores) -> dict[str, Scores]:
    delta: Scores = {}
    for key, old in base.items():
        new = candidate[key]
        delta[key] = None if old is None or new is None else new - old
    return {"baseline": base, "candidate": candidate, "delta": delta}


def compare(labels: list[str], baseline: list[bool], candidate: list[bool]) -> dict[str, Any]:
    before = list(zip(labels, baseline, strict=True))
    after = list(zip(labels, candidate, strict=True))
    return {
        **_pair(_score(before, None), _score(after, None)),
        "classes": {
            key: _pair(_score(before, key), _score(after, key)) for key in sorted(set(labels))
        },
    }


def replay_report(rows: dict[str, int]) -> dict[str, Any]:
    return {
        **rows,
        "coverage": "supplied_series_only",
        "alert_then_fold_scope": "candidate_only",
        "delta": {
            key: rows[f"candidate_{key}"] - rows[f"baseline_{key}"] for key in ("head", "flips")
        },
    }
