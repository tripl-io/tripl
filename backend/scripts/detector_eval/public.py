"""Public series are kept apart from reviewed (sparsely labelled) signals."""

from statistics import median
from typing import Any

from .baselines import baselines
from .cases import Case
from .episodes import Matches, score_episodes
from .report import compare


def paired(
    base: Matches, model: Matches, support: int, series_indices: list[int]
) -> dict[str, Any]:
    shared = base.keys() & model.keys()
    differences = [model[k] - base[k] for k in shared]
    return {
        "shared": len(shared),
        "disagreements": [
            {
                "series_index": series_indices[j],
                "bucket_index": i,
                "only": "baseline" if (j, i) in base else "model",
            }
            for j, i in sorted(base.keys() ^ model.keys())
        ],
        "baseline_only": len(base.keys() - model.keys()),
        "model_only": len(model.keys() - base.keys()),
        "neither": support - len(base.keys() | model.keys()),
        "median_delta_minutes": median(differences) if differences else None,
        "earlier": sum(d < 0 for d in differences),
        "later": sum(d > 0 for d in differences),
    }


def combine(points: list[bool], trends: list[bool]) -> list[bool]:
    return [point or trend for point, trend in zip(points, trends, strict=True)]


def benchmark(
    cases: list[Case], before: list[bool], after: list[bool], trends: list[bool] | None = None
) -> dict[str, Any]:
    predictions = {"baseline": before, "candidate": after, **baselines(cases)}
    if trends is not None:
        predictions["mad_plus_trend"] = combine(predictions["seasonal_mad"], trends)
        predictions["weekly_plus_trend"] = combine(predictions["weekly_mad"], trends)
    result = {}
    for name, mode in [("all", None), ("counts", False), ("continuous", True)]:
        series_indices = [j for j, c in enumerate(cases) if mode is None or c.fractional == mode]
        chosen = [cases[j] for j in series_indices]
        if not chosen:
            continue
        mask = [mode is None or c.fractional == mode for c in cases for _ in c.labels]
        labels = [c.labels[i] for c in chosen for i in sorted(c.labels)]
        group: dict[str, Any] = {"series": len(chosen), "samples": len(labels)}
        matches: dict[str, Matches] = {}
        for model, hits in predictions.items():
            selected = [hit for hit, keep in zip(hits, mask, strict=True) if keep]
            scores, matches[model] = score_episodes(chosen, selected)
            group[model] = {
                "points": compare(labels, selected, selected)["candidate"],
                "incidents": scores,
            }
        old = group["baseline"]["incidents"]
        group["paired"] = {
            key: paired(matches["baseline"], v, old["support"], series_indices)
            for key, v in matches.items()
            if key != "baseline"
        }
        new = group["candidate"]["incidents"]
        group["delta"] = {
            key: None if old[key] is None or value is None else value - old[key]
            for key, value in new.items()
        }
        result[name] = group
    return result
