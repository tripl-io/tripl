"""Run each trusted revision with its own tripl imports and identical Python deps."""

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from .cases import Case

ROOT = Path(__file__).resolve().parents[3]


def commit(ref: str) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise ValueError(f"unknown local commit: {ref}")
    return result.stdout.strip()


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("evaluation budget exceeded")
    return remaining


def predict(
    sha: str, cases: list[Case], deadline: float, *, first_seen: bool = False
) -> list[bool]:
    payload = json.dumps(
        [
            [c.start.isoformat(), c.seconds, c.values, sorted(c.labels), c.fractional, first_seen]
            for c in cases
        ],
        allow_nan=False,
    )
    archive = subprocess.check_output(
        ["git", "archive", sha, "backend/src/tripl"], cwd=ROOT, timeout=_remaining(deadline)
    )
    with TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive)) as files:
            files.extractall(tmp, filter="data")
        output = subprocess.check_output(
            [sys.executable, "-I", str(Path(__file__).with_name("worker.py"))],
            cwd=tmp,
            text=True,
            input=payload,
            timeout=_remaining(deadline),
            env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
        )
    alerts: list[bool] = json.loads(output)
    if not isinstance(alerts, list) or not all(isinstance(a, bool) for a in alerts):
        raise ValueError("invalid detector response")
    return alerts
