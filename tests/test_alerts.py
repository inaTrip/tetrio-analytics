"""Tests for alerting, the heartbeat and the demo mode (run with: pytest).

No test sends a real message: requests.post is replaced by a fake.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
import requests

from src import pipeline, settings
from src.ingestion import tetrio_api
from src.monitoring import alerts, heartbeat
from src.monitoring.alerts import CRITICAL, WARNING, RunMetrics, evaluate_run


# ---------- evaluate_run: the alert rules ----------

def _normal(**overrides):
    values = dict(duration_s=460, warnings=0, players_today=35_900,
                  players_previous=35_950, raw_players_today=35_900)
    values.update(overrides)
    return RunMetrics(**values)


def test_normal_run_raises_no_alert():
    assert evaluate_run(_normal()) == []


@pytest.mark.parametrize("today, expected", [(33_000, WARNING), (25_000, CRITICAL)])
def test_player_count_change(today, expected):
    problems = evaluate_run(_normal(players_today=today, raw_players_today=today))
    assert [s for s, _ in problems] == [expected]


def test_slow_run_many_warnings_and_rejections():
    problems = evaluate_run(_normal(duration_s=1200, warnings=25,
                                    raw_players_today=37_000))
    assert len(problems) == 3                       # slow + warnings + rejected
    assert all(s == WARNING for s, _ in problems)


def test_first_day_without_previous_snapshot_is_not_an_alert():
    assert evaluate_run(_normal(players_previous=None)) == []


# ---------- send_alert: delivery ----------

class _FakeResponse:
    def __init__(self, status=204):
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"HTTP {self.status}")


def test_no_webhook_configured_does_not_fail(monkeypatch):
    monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("must not post"))
    assert alerts.send_alert(CRITICAL, "test", ["detail"]) is False


def test_alert_is_posted_and_truncated(monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://example.invalid/webhook")
    sent = {}

    def fake_post(url, json, timeout):
        sent.update(json)
        return _FakeResponse()

    monkeypatch.setattr(requests, "post", fake_post)
    assert alerts.send_alert(WARNING, "title", ["x" * 5000]) is True
    assert sent["content"].startswith("**[WARNING] TETR.IO pipeline: title**")
    assert len(sent["content"]) <= alerts.DISCORD_MAX_CHARS


def test_unreachable_discord_does_not_raise(monkeypatch):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://example.invalid/webhook")

    def broken_post(*args, **kwargs):
        raise requests.ConnectionError("no network")

    monkeypatch.setattr(requests, "post", broken_post)
    assert alerts.send_alert(CRITICAL, "title", []) is False


# ---------- pipeline: failure path ----------

def test_simulated_failure_sends_critical_alert(monkeypatch):
    calls = []
    monkeypatch.setattr(alerts, "send_alert", lambda sev, title, d: calls.append((sev, title)))
    assert pipeline.main(["--simulate-failure"]) == 1
    assert calls == [(CRITICAL, "Pipeline FAILED")]


# ---------- heartbeat ----------

def _write_snapshot(folder, fetched_at):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "leaderboard_2026-12-14.json").write_text(
        json.dumps({"fetched_at": fetched_at.isoformat(), "n_players": 1, "players": []}))


def test_heartbeat_alerts_on_old_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "RAW_API_DIR", tmp_path / "tetrio")
    now = datetime(2026, 12, 15, 23, 37, tzinfo=timezone.utc)
    _write_snapshot(tmp_path / "tetrio", now - timedelta(hours=50))
    calls = []
    monkeypatch.setattr(heartbeat, "send_alert", lambda *a: calls.append(a))
    assert heartbeat.main(now) == 1
    assert calls and calls[0][0] == CRITICAL


def test_heartbeat_ok_on_recent_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "RAW_API_DIR", tmp_path / "tetrio")
    now = datetime(2026, 12, 15, 23, 37, tzinfo=timezone.utc)
    _write_snapshot(tmp_path / "tetrio", now - timedelta(hours=2))
    monkeypatch.setattr(heartbeat, "send_alert", lambda *a: pytest.fail("no alert expected"))
    assert heartbeat.main(now) == 0


# ---------- demo mode ----------

def test_demo_fetch_stops_early_and_never_touches_raw(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DEMO_DIR", tmp_path / "demo")
    monkeypatch.setattr(settings, "RAW_API_DIR", tmp_path / "raw")
    monkeypatch.setattr(settings, "ROOT", tmp_path)
    monkeypatch.setattr(settings, "REQUEST_DELAY_S", 0)
    page = [{"_id": str(i), "username": f"u{i}", "league": {"tr": 1.0, "rank": "a"},
             "p": {"pri": i, "sec": 0, "ter": 0}} for i in range(100)]
    calls = []
    monkeypatch.setattr(tetrio_api, "_get_page",
                        lambda session, after: calls.append(after) or page)

    tetrio_api.run_demo(pages=3)

    assert len(calls) == 3                                   # stopped after 3 pages
    saved = json.loads((tmp_path / "demo" / "leaderboard_demo.json").read_text())
    assert saved["n_players"] == 300
    assert not (tmp_path / "raw").exists()                   # raw layer untouched
