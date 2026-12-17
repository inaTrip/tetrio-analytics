"""Scalability benchmark: processing time and peak memory vs. history size.

Generates synthetic raw snapshots with the same structure and size as the real
API files (~36,000 players, ~11.6 MB per day), runs the real processing,
integration and load code on them, and reports time and peak memory.

All data is written to a temporary folder that is deleted at the end: the real
data/ folder is never touched.

Run from the repository root:
    python -m notebooks.scalability_benchmark --days 12 24 48 96

Results are used in docs/scalability.md.
"""
import argparse
import json
import logging
import random
import resource
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from src import settings

PLAYERS_PER_DAY = 36_000
RANKS = ["d", "d+", "c-", "c", "c+", "b-", "b", "b+", "a-", "a", "a+",
         "s-", "s", "s+", "ss", "u", "x", "x+"]


def _write_kaggle(folder: Path, ids: list[str]) -> None:
    """Synthetic 2023 baseline with the real CSV's columns (45,197 rows)."""
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"id": ids[i], "username": f"player_{i}", "gamesplayed": 500, "gameswon": 250,
             "tr": random.uniform(0, 25_000), "glicko": random.uniform(500, 4_500),
             "rd": random.uniform(60, 120), "rank": random.choice(RANKS),
             "bestrank": random.choice(RANKS), "apm": random.uniform(5, 180),
             "pps": random.uniform(0.5, 3.5), "vs": random.uniform(10, 360),
             "verified": False, "country": "ES", "40l_sprint": random.uniform(15, 120),
             "blitz": random.uniform(1e4, 1e6)} for i in range(45_197)]
    pd.DataFrame(rows).to_csv(folder / settings.KAGGLE_FILE, index=False)


def _write_day(folder: Path, day: date, offset: int, ids: list[str]) -> None:
    """One synthetic daily snapshot with the real JSON structure."""
    players = []
    for i in range(PLAYERS_PER_DAY):
        idx = (i * 7 + offset * 13) % len(ids)       # players overlap between days
        players.append({
            "_id": ids[idx], "username": f"player_{idx}",
            "country": random.choice(["ES", "US", "JP", "KR", None]),
            "league": {"gamesplayed": random.randint(1, 5_000),
                       "gameswon": random.randint(0, 2_500),
                       "glicko": random.uniform(500, 4_800), "rd": random.uniform(60, 120),
                       "tr": random.uniform(0, 25_000), "gxe": random.uniform(0, 100),
                       "rank": random.choice(RANKS), "bestrank": random.choice(RANKS),
                       "apm": round(random.uniform(5, 190), 2),
                       "pps": round(random.uniform(0.5, 3.6), 2),
                       "vs": round(random.uniform(10, 380), 2), "decaying": False}})
    payload = {"snapshot_date": day.isoformat(), "fetched_at": f"{day}T20:14:00+00:00",
               "n_players": len(players), "players": players}
    (folder / f"leaderboard_{day.isoformat()}.json").write_text(json.dumps(payload))


def _peak_memory_mb() -> float:
    """Peak resident memory of this process (ru_maxrss is KB on Linux, bytes on macOS)."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 1024 / 1024 if sys.platform == "darwin" else peak / 1024


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, nargs="+", default=[12, 24, 48],
                        help="history sizes to test, in days (ascending)")
    args = parser.parse_args()

    random.seed(0)
    ids = [f"{i:024x}" for i in range(60_000)]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # Point every path of the pipeline to the temporary folder, including the
        # logs, so benchmark runs never appear in the real logs/pipeline.log.
        # The pipeline modules are imported only after this, so the logger
        # picks up the temporary log folder.
        settings.ROOT = root
        settings.LOG_DIR = root / "logs"
        from src.load import warehouse
        from src.transformation import integrate
        logging.getLogger("pipeline").setLevel(logging.WARNING)   # quiet console

        settings.RAW_API_DIR = root / "raw" / "tetrio"
        settings.RAW_KAGGLE_DIR = root / "raw" / "tl_data"
        settings.CURATED_DIR = root / "curated"
        settings.WAREHOUSE_DIR = root / "warehouse"
        settings.WAREHOUSE_PATH = settings.WAREHOUSE_DIR / "tetrio.duckdb"
        settings.RAW_API_DIR.mkdir(parents=True)
        _write_kaggle(settings.RAW_KAGGLE_DIR, ids)

        print(f"{'days':>5} {'rows':>11} {'process_s':>10} {'load_s':>7} "
              f"{'total_s':>8} {'peak_MB':>8} {'parquet_MB':>11} {'duckdb_MB':>10}")
        written = 0
        for days in sorted(args.days):
            for d in range(written, days):
                _write_day(settings.RAW_API_DIR, date(2026, 1, 1) + timedelta(days=d), d, ids)
            written = days

            t0 = time.perf_counter()
            integrate.run()
            t1 = time.perf_counter()
            warehouse.run()
            t2 = time.perf_counter()

            rows = days * PLAYERS_PER_DAY + 45_197
            parquet_mb = (settings.CURATED_DIR / "player_snapshots.parquet").stat().st_size / 1e6
            duckdb_mb = settings.WAREHOUSE_PATH.stat().st_size / 1e6
            print(f"{days:>5} {rows:>11,} {t1 - t0:>10.1f} {t2 - t1:>7.1f} {t2 - t0:>8.1f} "
                  f"{_peak_memory_mb():>8.0f} {parquet_mb:>11.0f} {duckdb_mb:>10.0f}")


if __name__ == "__main__":
    main()
