"""Frozen NAB cohorts. Split whole series before running a detector."""

from datetime import UTC, datetime
from statistics import fmean

from .cases import Case


class ExcludedSeries(ValueError):
    """An explicit exclusion in the coverage report."""


def partition(name: str) -> str:
    # Reserve known-cause data and selected unseen AWS, tweet and artificial series.
    held = (
        "realKnownCause/",
        "realTweets/Twitter_volume_KO.",
        "realTweets/Twitter_volume_PFE.",
        "realTweets/Twitter_volume_UPS.",
        "realAWSCloudwatch/ec2_cpu_utilization_fe7f93.",
        "realAWSCloudwatch/rds_cpu_",
        "realAWSCloudwatch/grok_",
        "artificialWithAnomaly/art_daily_nojump.",
        "artificialNoAnomaly/art_daily_small_noise.",
    )
    return "holdout" if name.startswith(held) else "dev"


def aggregate(raw: Case, seconds: int, fractional: bool) -> Case:
    if seconds not in (900, 3600, 21600, 86400) or seconds % raw.seconds:
        raise ExcludedSeries("choose a supported multiple of the source interval")
    width = seconds // raw.seconds
    epoch = int(raw.start.timestamp())
    first = (-epoch % seconds + raw.seconds - 1) // raw.seconds
    start = datetime.fromtimestamp((epoch + first * raw.seconds) // seconds * seconds, UTC)
    size = (len(raw.values) - first) // width
    if size <= 7:
        raise ExcludedSeries("need at least eight complete output buckets")
    values = tuple(
        (fmean if fractional else sum)(raw.values[i : i + width])
        for i in range(first, first + size * width, width)
    )
    indices = [i for i, v in raw.labels.items() if v == "anomaly"]
    events = [(i - first) // width for i in indices]
    if len(set(events)) != len(events) or any(i < 7 or i >= size for i in events):
        raise ExcludedSeries("label lost to warm-up, partial edges or bin collision")
    delays = {
        j: (start.timestamp() + (j + 1) * seconds - epoch - i * raw.seconds) / 60
        for i, j in zip(indices, events, strict=True)
    }
    return Case(
        start,
        seconds,
        values,
        {i: "anomaly" if i in events else "normal" for i in range(7, size)},
        fractional,
        delays,
    )
