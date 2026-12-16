"""Heartbeat ("dead man's switch"): alert if no new snapshot arrived.

If the scheduler does not start the pipeline at all, the pipeline cannot
alert about itself. This small script runs as a SEPARATE scheduled job and
only checks how old the newest raw snapshot is.

Run from the repository root:
    python -m src.monitoring.heartbeat

Limitation: it runs on the same machine as the cron job, so it does not
catch the case where that machine is switched off. It does catch a broken
cron entry, a pipeline that crashed before logging, or a missing Python
environment. Running it on GitHub Actions (planned) removes the limitation.
"""
import json
import sys
from datetime import datetime, timezone

from src import settings
from src.monitoring.alerts import CRITICAL, send_alert
from src.monitoring.logger import get_logger

log = get_logger("monitoring.heartbeat")


def newest_snapshot_age_hours(now: datetime | None = None) -> float | None:
    """Hours since the newest raw snapshot was fetched (None if there is none)."""
    files = sorted(settings.RAW_API_DIR.glob("leaderboard_*.json"))
    if not files:
        return None
    with open(files[-1], encoding="utf-8") as f:
        fetched_at = datetime.fromisoformat(json.load(f)["fetched_at"])
    now = now or datetime.now(timezone.utc)
    return (now - fetched_at).total_seconds() / 3600


def main(now: datetime | None = None) -> int:
    """Return 0 if a recent snapshot exists, 1 (and alert) otherwise."""
    age = newest_snapshot_age_hours(now)
    limit = settings.HEARTBEAT_MAX_AGE_H

    if age is None:
        send_alert(CRITICAL, "No snapshot found", ["data/raw/tetrio/ is empty"])
        return 1
    if age > limit:
        send_alert(CRITICAL, "No new snapshot", [
            f"Newest snapshot is {age:.1f} h old (limit {limit} h)",
            "The daily run did not happen or did not save its data",
            "Today's leaderboard cannot be recovered later: run the pipeline today",
        ])
        return 1

    log.info("Heartbeat OK: newest snapshot is %.1f h old", age)
    return 0


if __name__ == "__main__":
    sys.exit(main())
