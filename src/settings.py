"""Central configuration: paths, API settings and environment variables.

Every module imports its settings from here, so a path or a limit is
changed in one place only.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# Repository root = the folder that contains src/
ROOT = Path(__file__).resolve().parent.parent

# Load secrets (Kaggle token, User-Agent...) from .env into os.environ.
# The kaggle CLI, called as a subprocess, inherits these variables.
load_dotenv(ROOT / ".env")

# ---------- Paths (storage layers) ----------
DATA_DIR = ROOT / "data"
RAW_API_DIR = DATA_DIR / "raw" / "tetrio"       # raw layer, D1 (one JSON per day)
RAW_KAGGLE_DIR = DATA_DIR / "raw" / "tl_data"   # raw layer, D2 (one-off download)
CURATED_DIR = DATA_DIR / "curated"              # cleaned + integrated tables
WAREHOUSE_DIR = DATA_DIR / "warehouse"            # DuckDB file (not committed)
WAREHOUSE_PATH = WAREHOUSE_DIR / "tetrio.duckdb"
WAREHOUSE_SQL_DIR = ROOT / "warehouse"          # schema.sql, load.sql, queries.sql
DEMO_DIR = DATA_DIR / "demo"                    # live-demo fetches (never mixed with raw)
LOG_DIR = ROOT / "logs"

# ---------- D1: TETR.IO API ----------
TETRIO_BASE_URL = "https://ch.tetr.io/api"
TETRIO_USER_AGENT = os.getenv(
    "TETRIO_USER_AGENT", "tetrio-analytics-usj (student project)"
)
PAGE_LIMIT = 100          # players per request (API maximum)
REQUEST_DELAY_S = 1.0     # API rule: about one request per second
MAX_RETRIES = 5           # attempts per page before giving up
MAX_PAGES = 2000          # safety cap: stops an endless loop if pagination breaks

# ---------- D2: Kaggle 2023 snapshot ----------
KAGGLE_SLUG = "inferno2332/tl-data"
KAGGLE_FILE = "tl-data-09-2023.csv"
# The file name only gives the month; the 1st is used as an approximation.
KAGGLE_SNAPSHOT_DATE = "2023-09-01"

# ---------- Dashboard publish (Google Sheets -> Looker Studio) ----------
# The Sheet ID is the long code in the Sheet's URL:
#   https://docs.google.com/spreadsheets/d/<DASHBOARD_SHEET_ID>/edit
# If it is empty, the publish step is skipped (pipeline still runs).
DASHBOARD_SHEET_ID = os.getenv("DASHBOARD_SHEET_ID", "").strip()
# JSON key of the Google service account, pasted as ONE line in .env (a secret:
# never committed). Same variable name as the GitHub Secret planned in
# docs/orchestration.md, so the code is identical locally and in GitHub Actions.
GOOGLE_APPLICATION_CREDENTIALS_JSON = os.getenv(
    "GOOGLE_APPLICATION_CREDENTIALS_JSON", "").strip()
DASHBOARD_DIR = DATA_DIR / "dashboard"    # dry-run CSV output (not committed)
DASHBOARD_MIN_GROUP = 10                  # privacy: hide groups smaller than this

# ---------- Alerting (docs/monitoring.md) ----------
# The webhook URL is a secret: it is read from .env (ALERT_WEBHOOK_URL) by
# src/monitoring/alerts.py, never written here.
# Thresholds come from the observed runs: ~0.2% daily change in player count,
# ~460 s per run.
ALERT_COUNT_CHANGE_WARN = 0.05     # A3: |change| vs. previous day > 5%  -> warning
ALERT_COUNT_CHANGE_CRIT = 0.20     # A3: |change| vs. previous day > 20% -> critical
ALERT_REJECTED_SHARE_WARN = 0.01   # A4: > 1% of today's raw rows rejected
ALERT_SLOW_RUN_S = 900             # A5: run longer than 2x the usual ~460 s
ALERT_MAX_WARNINGS = 10            # A6: warnings (mostly API retries) in one run
HEARTBEAT_MAX_AGE_H = 26           # A7: newest snapshot older than this -> critical
