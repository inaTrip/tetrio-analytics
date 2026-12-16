"""Alerting: notify the team on Discord when the pipeline needs attention.

Two parts:
  - evaluate_run(): pure function that turns the figures of one run into a
    list of problems (severity + message), using the thresholds in settings.
  - send_alert(): sends ONE message per run to a Discord webhook.

Design rules (see docs/monitoring.md):
  - No message on a normal run (avoids alert fatigue).
  - All problems of one run go in one message.
  - Alerting must never break the pipeline: if the webhook is not configured
    or Discord is unreachable, the problem is logged and the run continues.
"""
import json
import os
import socket
from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd
import requests

from src import settings
from src.monitoring.logger import get_logger

log = get_logger("monitoring.alerts")

CRITICAL = "CRITICAL"
WARNING = "WARNING"
DISCORD_MAX_CHARS = 2000          # Discord rejects longer messages


@dataclass
class RunMetrics:
    """Figures of one pipeline run that the alert rules look at."""
    duration_s: float
    warnings: int                         # WARNING log lines during the run
    players_today: int | None = None      # valid rows in the latest API snapshot
    players_previous: int | None = None   # valid rows in the previous API snapshot
    raw_players_today: int | None = None  # rows in the latest raw file (before checks)


def evaluate_run(m: RunMetrics) -> list[tuple[str, str]]:
    """Apply the alert rules to one run. Returns [] when everything is normal."""
    problems: list[tuple[str, str]] = []

    # A3: player count changed abnormally vs. the previous day.
    if m.players_today is not None and m.players_previous:
        change = (m.players_today - m.players_previous) / m.players_previous
        text = (f"Player count changed {change:+.1%} vs. previous snapshot "
                f"({m.players_previous:,} -> {m.players_today:,})")
        if abs(change) > settings.ALERT_COUNT_CHANGE_CRIT:
            problems.append((CRITICAL, text))
        elif abs(change) > settings.ALERT_COUNT_CHANGE_WARN:
            problems.append((WARNING, text))

    # A4: too many rows rejected by the quality checks.
    if m.raw_players_today and m.players_today is not None:
        rejected = (m.raw_players_today - m.players_today) / m.raw_players_today
        if rejected > settings.ALERT_REJECTED_SHARE_WARN:
            problems.append((WARNING, f"Quality checks rejected {rejected:.1%} of "
                                      f"today's rows ({m.raw_players_today:,} raw)"))

    # A5: run much slower than usual.
    if m.duration_s > settings.ALERT_SLOW_RUN_S:
        problems.append((WARNING, f"Run took {m.duration_s:.0f} s "
                                  f"(threshold {settings.ALERT_SLOW_RUN_S} s)"))

    # A6: many warnings (mostly API retries) in one run.
    if m.warnings > settings.ALERT_MAX_WARNINGS:
        problems.append((WARNING, f"{m.warnings} warnings logged during the run "
                                  f"(threshold {settings.ALERT_MAX_WARNINGS})"))
    return problems


def collect_metrics(duration_s: float, warnings: int) -> RunMetrics:
    """Read today's and the previous snapshot sizes from the curated and raw layers."""
    metrics = RunMetrics(duration_s=duration_s, warnings=warnings)

    snapshots_path = settings.CURATED_DIR / "player_snapshots.parquet"
    if snapshots_path.exists():
        df = pd.read_parquet(snapshots_path, columns=["source", "snapshot_date"])
        counts = (df[df["source"] == "tetrio_api"]
                  .groupby("snapshot_date").size().sort_index())
        if len(counts) >= 1:
            metrics.players_today = int(counts.iloc[-1])
        if len(counts) >= 2:
            metrics.players_previous = int(counts.iloc[-2])

    raw_files = sorted(settings.RAW_API_DIR.glob("leaderboard_*.json"))
    if raw_files:
        with open(raw_files[-1], encoding="utf-8") as f:
            metrics.raw_players_today = json.load(f).get("n_players")
    return metrics


def format_message(severity: str, title: str, details: list[str]) -> str:
    """Build the Discord text: severity, title, one line per detail."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"**[{severity}] TETR.IO pipeline: {title}**"]
    lines += [f"- {d}" for d in details]
    lines.append(f"_{now} on {socket.gethostname()}. Details: logs/pipeline.log_")
    text = "\n".join(lines)
    if len(text) > DISCORD_MAX_CHARS:
        text = text[: DISCORD_MAX_CHARS - 20] + "\n... (truncated)"
    return text


def send_alert(severity: str, title: str, details: list[str]) -> bool:
    """Send one alert to Discord. Returns True if it was delivered.

    Never raises: a failure to alert is logged, but must not stop the pipeline.
    """
    # Read at call time, so the webhook can be configured without code changes.
    url = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if not url:
        log.warning("Alert NOT sent (ALERT_WEBHOOK_URL not set): [%s] %s", severity, title)
        return False

    try:
        response = requests.post(
            url, json={"content": format_message(severity, title, details)}, timeout=10
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        # The URL is a secret: log only the error type, never the URL.
        log.error("Alert could not be delivered (%s): [%s] %s",
                  type(exc).__name__, severity, title)
        return False

    log.info("Alert sent to Discord: [%s] %s", severity, title)
    return True


def worst(problems: list[tuple[str, str]]) -> str:
    """Highest severity among the problems."""
    return CRITICAL if any(s == CRITICAL for s, _ in problems) else WARNING
