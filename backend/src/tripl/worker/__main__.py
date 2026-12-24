"""CLI entrypoint: ``python -m tripl.worker``."""

from __future__ import annotations

import argparse

from tripl.config import settings
from tripl.worker.supervisor import SupervisorConfig, run_worker


def _parse_args() -> SupervisorConfig:
    parser = argparse.ArgumentParser(
        prog="python -m tripl.worker",
        description="Run the tripl PostgreSQL-backed worker supervisor and scheduler.",
    )
    parser.add_argument(
        "--lanes",
        choices=("all", "fast", "warehouse"),
        default="all",
        help="Which job lanes this supervisor claims (default: all).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=settings.worker_concurrency,
        help="Number of child worker processes (default: WORKER_CONCURRENCY).",
    )
    parser.add_argument(
        "--fast-reserved",
        type=int,
        default=settings.worker_fast_reserved,
        help="Slots reserved for fast jobs when --lanes=all (default: WORKER_FAST_RESERVED).",
    )
    parser.add_argument(
        "--max-warehouse-per-org",
        type=int,
        default=settings.worker_max_warehouse_per_org,
        help=(
            "Max concurrent warehouse jobs per organization "
            "(default: WORKER_MAX_WAREHOUSE_PER_ORG)."
        ),
    )
    parser.add_argument(
        "--no-scheduler",
        action="store_true",
        help="Disable periodic cron/interval scheduling in this supervisor.",
    )
    parser.add_argument(
        "--max-tasks-per-child",
        type=int,
        default=200,
        help="Recycle a child process after N completed tasks (0 = never).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single scheduler + claim + drain cycle and exit.",
    )
    args = parser.parse_args()
    return SupervisorConfig(
        lanes=args.lanes,
        concurrency=max(1, args.concurrency),
        fast_reserved=max(0, args.fast_reserved),
        max_warehouse_per_org=max(0, args.max_warehouse_per_org),
        scheduler_enabled=not args.no_scheduler,
        max_tasks_per_child=max(0, args.max_tasks_per_child),
        lease_seconds=settings.worker_lease_seconds,
        heartbeat_seconds=float(settings.worker_heartbeat_seconds),
        max_lost_leases=settings.worker_max_lost_leases,
        paused=settings.worker_paused,
        once=args.once,
    )


def main() -> None:
    run_worker(_parse_args())


if __name__ == "__main__":
    main()
