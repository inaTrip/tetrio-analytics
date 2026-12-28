"""Cloud persistence tests; no Azure account, real tokens or network needed."""
import io
import json
import shutil
from types import SimpleNamespace
from datetime import datetime, timezone

import duckdb
import pandas as pd
import pytest

from src import pipeline, settings
from src.ingestion import tetrio_api
from src.monitoring import alerts
from src.storage.azure_blob import AzureStorage, API_PREFIX, KAGGLE_PREFIX


class FakeContainer:
    def __init__(self, blobs=None):
        self.blobs = dict(blobs or {})
        self.uploads = []

    def list_blobs(self, name_starts_with):
        return [SimpleNamespace(name=name) for name in sorted(self.blobs)
                if name.startswith(name_starts_with)]

    def download_blob(self, name):
        data = self.blobs[name]
        return SimpleNamespace(readinto=lambda stream: stream.write(data))

    def upload_blob(self, name, stream, overwrite):
        if name in self.blobs and not overwrite:
            raise RuntimeError("Blob already exists")
        self.uploads.append(name)
        self.blobs[name] = stream.read()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ROOT", tmp_path)
    monkeypatch.setattr(settings, "RAW_API_DIR", tmp_path / "data/raw/tetrio")
    monkeypatch.setattr(settings, "RAW_KAGGLE_DIR", tmp_path / "data/raw/tl_data")
    monkeypatch.setattr(settings, "CURATED_DIR", tmp_path / "data/curated")
    monkeypatch.setattr(settings, "WAREHOUSE_DIR", tmp_path / "data/warehouse")
    monkeypatch.setattr(settings, "WAREHOUSE_PATH", tmp_path / "data/warehouse/test.duckdb")
    monkeypatch.setattr(settings, "STORAGE_BACKEND", "azure")
    monkeypatch.setattr(alerts, "send_alert", lambda *args: False)
    return tmp_path


def player():
    return {"_id": "p1", "username": "demo", "country": "ES",
            "league": {"tr": 18000.0, "rank": "s", "apm": 90.0,
                       "pps": 2.0, "vs": 180.0, "gamesplayed": 10,
                       "gameswon": 5, "decaying": False}}


def snapshot(day):
    return json.dumps({"snapshot_date": day,
                       "fetched_at": day + "T12:00:00+00:00",
                       "n_players": 1, "players": [player()]}).encode()


def test_refuse_local_only_history_without_explicit_seed(workspace):
    name = "leaderboard_2026-12-01.json"
    settings.RAW_API_DIR.mkdir(parents=True)
    path = settings.RAW_API_DIR / name
    path.write_bytes(snapshot("2026-12-01"))
    container = FakeContainer()
    with pytest.raises(RuntimeError, match="seed-local-history"):
        AzureStorage(container).restore_raw()
    assert container.blobs == {}
    assert path.read_bytes() == snapshot("2026-12-01")


def test_seed_imports_missing_history_and_cloud_wins_conflicts(workspace):
    first, second = "leaderboard_2026-12-01.json", "leaderboard_2026-12-02.json"
    settings.RAW_API_DIR.mkdir(parents=True)
    (settings.RAW_API_DIR / first).write_bytes(b"old local version")
    (settings.RAW_API_DIR / second).write_bytes(snapshot("2026-12-02"))
    container = FakeContainer({API_PREFIX + first: snapshot("2026-12-01")})
    storage = AzureStorage(container)
    storage.restore_raw(seed_local_history=True)
    assert container.uploads == [API_PREFIX + second]
    assert (settings.RAW_API_DIR / first).read_bytes() == snapshot("2026-12-01")
    assert container.blobs[API_PREFIX + second] == snapshot("2026-12-02")


def test_rejects_unexpected_raw_path(workspace):
    container = FakeContainer({"raw/tetrio/../../unexpected": b"data"})
    with pytest.raises(ValueError, match="Unsupported raw blob"):
        AzureStorage(container).restore_raw()
    assert not settings.RAW_API_DIR.exists()


def test_incomplete_download_never_replaces_local_raw(workspace, monkeypatch):
    name = "leaderboard_2026-12-01.json"
    settings.RAW_API_DIR.mkdir(parents=True)
    path = settings.RAW_API_DIR / name
    path.write_bytes(b"previous")
    container = FakeContainer({API_PREFIX + name: snapshot("2026-12-01")})

    class BrokenDownload:
        def readinto(self, stream):
            stream.write(b"partial")
            raise OSError("interrupted")

    monkeypatch.setattr(container, "download_blob", lambda name: BrokenDownload())
    with pytest.raises(OSError):
        AzureStorage(container).restore_raw()
    assert path.read_bytes() == b"previous"
    assert list(settings.RAW_API_DIR.iterdir()) == [path]


def test_full_pipeline_persists_and_restores_on_empty_runner(workspace, monkeypatch):
    old_key = API_PREFIX + "leaderboard_2026-12-01.json"
    csv_key = KAGGLE_PREFIX + settings.KAGGLE_FILE
    container = FakeContainer({old_key: snapshot("2026-12-01"),
                               csv_key: b"id,username,country,rank,tr\np1,old,ES,a,17000\n"})
    monkeypatch.setattr(AzureStorage, "from_settings", lambda: AzureStorage(container))
    monkeypatch.setattr(tetrio_api, "fetch_leaderboard", lambda: [player()])
    import src.ingestion.kaggle_loader as kaggle_loader
    monkeypatch.setattr(kaggle_loader.subprocess, "run",
                        lambda *a, **k: pytest.fail("Kaggle CSV should be restored"))

    assert pipeline.main([]) == 0
    today = datetime.now(timezone.utc).date().isoformat()
    today_key = API_PREFIX + f"leaderboard_{today}.json"
    assert today_key in container.blobs
    assert old_key not in container.uploads
    assert csv_key not in container.uploads
    assert len(container.blobs) == 7  # 2 snapshots, 1 CSV, 3 Parquet, 1 DuckDB
    uploaded = pd.read_parquet(io.BytesIO(container.blobs["curated/player_snapshots.parquet"]))
    assert len(uploaded) == 3
    assert container.blobs["warehouse/tetrio.duckdb"] == settings.WAREHOUSE_PATH.read_bytes()
    with duckdb.connect(str(settings.WAREHOUSE_PATH), read_only=True) as con:
        assert con.execute("SELECT COUNT(*) FROM fact_player_snapshot").fetchone()[0] == 3

    # Simulate the next GitHub runner with a completely empty working directory.
    shutil.rmtree(workspace / "data")
    container.uploads.clear()
    monkeypatch.setattr(tetrio_api, "fetch_leaderboard",
                        lambda: pytest.fail("skip-fetch must not call API"))
    assert pipeline.main(["--skip-fetch"]) == 0
    assert len(list(settings.RAW_API_DIR.glob("*.json"))) == 2
    assert set(container.uploads) == {
        "curated/player_snapshots.parquet", "curated/players.parquet",
        "curated/player_progression.parquet", "warehouse/tetrio.duckdb",
    }


def test_default_local_pipeline_never_creates_cloud_client(workspace, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_BACKEND", "local")
    monkeypatch.setattr(AzureStorage, "from_settings",
                        lambda: pytest.fail("local pipeline contacted Azure"))
    for module in (pipeline.kaggle_loader, pipeline.tetrio_api,
                   pipeline.integrate, pipeline.warehouse):
        monkeypatch.setattr(module, "run", lambda: None)
    assert pipeline.main([]) == 0


def test_demo_mode_never_creates_cloud_client(workspace, monkeypatch):
    monkeypatch.setattr(AzureStorage, "from_settings",
                        lambda: pytest.fail("demo contacted Azure"))
    monkeypatch.setattr(tetrio_api, "run_demo", lambda pages: None)
    assert pipeline.main(["--demo-pages", "1"]) == 0


def test_full_fetch_fails_on_missing_pagination_cursor(monkeypatch):
    monkeypatch.setattr(tetrio_api, "_get_page", lambda session, after: [{
        "_id": str(i)} for i in range(settings.PAGE_LIMIT)])
    with pytest.raises(RuntimeError, match="incomplete"):
        tetrio_api.fetch_leaderboard()


def test_full_fetch_fails_on_page_cap(monkeypatch):
    monkeypatch.setattr(settings, "MAX_PAGES", 1)
    monkeypatch.setattr(settings, "REQUEST_DELAY_S", 0)
    monkeypatch.setattr(tetrio_api, "_get_page", lambda session, after: [{
        "_id": str(i), "p": {"pri": i, "sec": 0, "ter": 0}}
        for i in range(settings.PAGE_LIMIT)])
    with pytest.raises(RuntimeError, match="incomplete"):
        tetrio_api.fetch_leaderboard()


def test_account_url_rejects_credentials_and_non_azure_hosts(monkeypatch):
    monkeypatch.setattr(settings, "AZURE_STORAGE_ACCOUNT_URL",
                        "https://example.invalid/?sig=secret")
    with pytest.raises(ValueError, match="HTTPS Azure Blob"):
        AzureStorage.from_settings()
