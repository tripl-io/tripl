"""Paired counterfactuals on the same real hourly counts, no production writes."""

from collections import Counter
from datetime import datetime
from pathlib import Path

from .alternatives import predict
from .baselines import baselines
from .cases import Case
from .hourly import verify, write_json
from .rescore import read


def perturb(xs: tuple[float, ...], i: int, n: int, factor: float) -> tuple[float, ...]:
    return xs[:i] + tuple(float(round(x * factor)) for x in xs[i : i + n]) + xs[i + n :]


def scores(xs: tuple[float, ...], start: datetime, i: int, mec: int) -> dict[str, list[bool]]:
    case = Case(start, 3600, xs, dict.fromkeys(range(i, i + 6), "normal"))
    return {**baselines([case], min_expected_count=mec), **predict(case, mec)}


TESTS = {"spike_x3": (1, 3.0), "drop_half": (1, 0.5), "outage": (6, 0.0), "rise_half": (6, 1.5)}


def challenge(root: Path, ids: list[str], mec: int) -> dict[str, dict[str, Counter[str]]]:
    tests = TESTS
    results: dict[str, dict[str, Counter[str]]] = {key: {} for key in tests}
    for j, name in enumerate(ids):
        row = read(root / "compact" / f"{name}.json")
        xs = tuple(map(float, row["count"]))
        start = datetime.fromisoformat(row["start"])
        # Rotate the intervention hour without selecting on any model output.
        i = len(xs) - 168 + j % 144
        if xs[i] < max(1, mec):
            continue
        original = scores(xs, start, i, mec)
        for key, (n, factor) in tests.items():
            altered = scores(perturb(xs, i, n, factor), start, i, mec)
            for model, hits in altered.items():
                c = results[key].setdefault(model, Counter())
                c["eligible"] += 1
                c["already_positive"] += int(original[model][0])
                c["new_first"] += int(hits[0] and not original[model][0])
                c["new_during"] += int(
                    any(x and not y for x, y in zip(hits[:n], original[model][:n], strict=True))
                )
    return results


if __name__ == "__main__":
    root = Path.cwd()
    meta = verify(root)
    write_json(
        root / "injections.json",
        {k: challenge(root, meta[k], m) for k, m in [("low", 0), ("all", 50)]},
    )
