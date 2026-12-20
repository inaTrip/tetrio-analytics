"""Publish stage: aggregate tables for the dashboard, written to Google Sheets.

Looker Studio cannot read the local DuckDB file, so after every load this
step computes the aggregate tables in warehouse/dashboard.sql and writes each
one to a tab of a Google Sheet, which Looker Studio uses as its data source.

Design (see docs/consumers.md and docs/privacy.md):
  - Only aggregates leave the warehouse: no player IDs, no usernames, and no
    group with fewer than DASHBOARD_MIN_GROUP players.
  - Independent of where raw/curated data is stored: it only reads the
    warehouse, so moving storage (e.g. to Azure) does not affect it.
  - Optional: if the Sheet is not configured, the step is skipped with a log
    line, so the pipeline keeps working on machines without credentials.

Run from the repository root:
    python -m src.publish.sheets              # publish to the configured Sheet
    python -m src.publish.sheets --dry-run    # write CSVs to data/dashboard/ only
"""
import argparse
import json
import math
import re
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd

from src import settings
from src.monitoring.logger import get_logger

log = get_logger("publish.sheets")

DASHBOARD_SQL = settings.WAREHOUSE_SQL_DIR / "dashboard.sql"
INFO_TAB = "info"
# Columns that must never be published (privacy check before any write).
FORBIDDEN_COLUMNS = {"player_id", "player_key", "username"}


# ---------------------------------------------------------------------------
# 1. Build the aggregate tables (pure, testable without Google)
# ---------------------------------------------------------------------------
def load_queries(path: Path = DASHBOARD_SQL) -> dict[str, str]:
    """Split dashboard.sql into {tab name: SQL} using the '-- name: x' markers."""
    text = path.read_text(encoding="utf-8")
    parts = re.split(r"^--\s*name:\s*(\w+)\s*$", text, flags=re.MULTILINE)
    # parts = [header, name1, sql1, name2, sql2, ...]
    queries = {name: sql.strip() for name, sql in zip(parts[1::2], parts[2::2])}
    if not queries:
        raise ValueError(f"No '-- name:' blocks found in {path}")
    return queries


def build_aggregates(con: duckdb.DuckDBPyConnection,
                     min_group: int = settings.DASHBOARD_MIN_GROUP
                     ) -> dict[str, pd.DataFrame]:
    """Run every dashboard query on an open warehouse connection."""
    tables = {}
    for name, sql in load_queries().items():
        df = con.execute(sql.replace("__MIN_GROUP__", str(int(min_group)))).df()
        leaked = FORBIDDEN_COLUMNS & set(df.columns)
        if leaked:     # defensive: a query edit must never expose individuals
            raise ValueError(f"Dashboard table '{name}' exposes {sorted(leaked)}")
        tables[name] = df
        log.info("Aggregate %-20s %6d rows", name, len(df))
    return tables


def info_table(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Small 'info' tab: when the dashboard data was refreshed and from what."""
    summary = tables.get("daily_summary")
    api = (summary[summary["source"] == "tetrio_api"]
           if summary is not None else pd.DataFrame())
    latest = api["snapshot_date"].max() if not api.empty else None
    return pd.DataFrame([
        ("updated_at_utc", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
        ("latest_snapshot", _cell(latest) if latest is not None else ""),
        ("api_snapshots", len(api)),
        ("min_group_size", settings.DASHBOARD_MIN_GROUP),
        ("note", "Aggregates only; groups smaller than min_group_size are hidden"),
    ], columns=["key", "value"])


# ---------------------------------------------------------------------------
# 2. Convert to plain cell values
# ---------------------------------------------------------------------------
def _cell(value):
    """One value as something the Sheets API accepts (JSON types only)."""
    if value is None or value is pd.NA or value is pd.NaT:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.strftime("%Y-%m-%d")       # ISO date: Looker Studio reads it
    if hasattr(value, "item"):                  # numpy scalar -> Python scalar
        return _cell(value.item())
    return value


def to_values(df: pd.DataFrame) -> list[list]:
    """Header row + data rows, ready for worksheet.update()."""
    rows = [[_cell(v) for v in row] for row in df.itertuples(index=False, name=None)]
    return [list(df.columns)] + rows


# ---------------------------------------------------------------------------
# 3. Outputs: Google Sheets, or local CSV files (dry run)
# ---------------------------------------------------------------------------
def write_csv(tables: dict[str, pd.DataFrame], out_dir: Path = settings.DASHBOARD_DIR
              ) -> Path:
    """Dry run: same tables as CSV files, to check them without Google."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_csv(out_dir / f"{name}.csv", index=False)
    log.info("Dry run: %d tables written to %s", len(tables),
             out_dir.relative_to(settings.ROOT))
    return out_dir


def _service_account_info(raw: str) -> dict:
    """Parse the service account key from .env; never log its content."""
    if not raw:
        raise ValueError("GOOGLE_APPLICATION_CREDENTIALS_JSON is not set in .env")
    try:
        info = json.loads(raw)
    except json.JSONDecodeError as exc:
        # Only the position is reported: the message must not echo the key.
        raise ValueError("GOOGLE_APPLICATION_CREDENTIALS_JSON is not valid JSON "
                         f"(line {exc.lineno}, column {exc.colno}). Paste the key "
                         "as one line between single quotes") from None
    if info.get("type") != "service_account" or "client_email" not in info:
        raise ValueError("GOOGLE_APPLICATION_CREDENTIALS_JSON is not a "
                         "service account key")
    return info


def publish_to_sheets(tables: dict[str, pd.DataFrame], sheet_id: str,
                      credentials: dict) -> None:
    """Replace the content of one tab per table in the Google Sheet."""
    import gspread    # imported here: only needed when actually publishing

    client = gspread.service_account_from_dict(credentials)
    spreadsheet = client.open_by_key(sheet_id)
    existing = {ws.title: ws for ws in spreadsheet.worksheets()}

    for name, df in tables.items():
        values = to_values(df)
        n_rows, n_cols = len(values), max(len(values[0]), 1)
        ws = existing.get(name) or spreadsheet.add_worksheet(
            title=name, rows=n_rows, cols=n_cols)
        # Resize to the exact table size: removes leftover rows from a longer
        # previous version, and makes room if the table grew.
        ws.resize(rows=n_rows, cols=n_cols)
        ws.update(values=values, range_name="A1", value_input_option="USER_ENTERED")
        log.info("Published tab %-20s %6d rows", name, n_rows - 1)

    # A new spreadsheet starts with an empty "Sheet1"/"Hoja 1": remove it once
    # our tabs exist, so Looker Studio users do not pick it by mistake.
    for title, ws in existing.items():
        if title not in tables and ws.get_all_values() == [] \
                and len(spreadsheet.worksheets()) > 1:
            spreadsheet.del_worksheet(ws)


def run(dry_run: bool = False) -> dict[str, pd.DataFrame] | None:
    """Publish entry point used by the pipeline. Returns the tables, or None if skipped."""
    if not settings.WAREHOUSE_PATH.exists():
        raise FileNotFoundError(f"Run the load step first: {settings.WAREHOUSE_PATH}")

    if not dry_run and not settings.DASHBOARD_SHEET_ID:
        log.info("DASHBOARD_SHEET_ID not set: dashboard publish skipped")
        return None
    credentials = (None if dry_run else
                   _service_account_info(settings.GOOGLE_APPLICATION_CREDENTIALS_JSON))

    # Read-only: the publish step can never modify the warehouse.
    con = duckdb.connect(str(settings.WAREHOUSE_PATH), read_only=True)
    try:
        tables = build_aggregates(con)
    finally:
        con.close()
    tables[INFO_TAB] = info_table(tables)

    if dry_run:
        write_csv(tables)
    else:
        publish_to_sheets(tables, settings.DASHBOARD_SHEET_ID, credentials)
        log.info("Dashboard data published to Google Sheet %s", settings.DASHBOARD_SHEET_ID)
    return tables


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Publish dashboard aggregates")
    parser.add_argument("--dry-run", action="store_true",
                        help="write CSVs to data/dashboard/ instead of Google Sheets")
    run(dry_run=parser.parse_args().dry_run)
