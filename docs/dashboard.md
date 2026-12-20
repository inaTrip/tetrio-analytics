# Dashboard: Google Sheets → Looker Studio

Looker Studio cannot read the local DuckDB file. After every load, the pipeline therefore computes a set of **aggregate tables** (`warehouse/dashboard.sql`) and writes each one to a tab of a Google Sheet (`src/publish/sheets.py`). Looker Studio uses that Sheet as its data source.

```
DuckDB warehouse ──(publish, daily after load)──> Google Sheet (one tab per table) ──> Looker Studio
```

The publish step only reads the warehouse, so moving the raw / curated storage (e.g. to Azure) does not change it.

## Published tables

| Tab | Grain | Main columns |
|---|---|---|
| `daily_summary` | snapshot | players, avg / median / p99 TR, decaying share, active and new players |
| `rank_distribution` | snapshot × rank | players, share of the snapshot |
| `tr_thresholds` | snapshot × rank | min / median / max TR (rank boundaries over time) |
| `playstyle_by_rank` | snapshot × rank | avg APM, PPS, VS, attack per piece, VS per APM |
| `rank_transitions` | 2023 rank × current rank | players, rank steps |
| `progression_by_rank` | 2023 rank | retention, median TR change, share that climbed |
| `country_summary` | country (latest snapshot) | players, avg / median TR, APM, PPS, share SS or above |
| `info` | – | last refresh time, latest snapshot date |

**Privacy (`docs/privacy.md`, `docs/consumers.md`):** no `player_id` or username is ever published (the code refuses to publish a table with those columns), and groups with fewer than `DASHBOARD_MIN_GROUP` (10) players are hidden.

## One-time setup

1. **Google Cloud service account** (free): in console.cloud.google.com create a project, enable the **Google Sheets API** and the **Google Drive API**, create a service account and download a **JSON key**.
2. Convert the downloaded key to one line and paste it into `.env` (step 4). The file itself is not used by the pipeline: delete it afterwards or keep it outside the repository, never commit it.
   ```bash
   python -c "import json,sys; print(json.dumps(json.load(open(sys.argv[1]))))" ~/Downloads/<key>.json
   ```
3. **Create an empty Google Sheet** and **share it with the service account's e-mail** (the `client_email` in the JSON, `...@....iam.gserviceaccount.com`) as **Editor**.
4. Copy the Sheet ID from its URL (`https://docs.google.com/spreadsheets/d/<ID>/edit`) into `.env`:
   ```
   DASHBOARD_SHEET_ID=<ID>
   GOOGLE_APPLICATION_CREDENTIALS_JSON='{"type":"service_account",...}'   # output of step 2, single quotes
   ```
5. `pip install -r requirements.txt` (adds `gspread`).

## Run

```bash
python -m src.publish.sheets --dry-run   # check the tables as CSV in data/dashboard/ (no Google)
python -m src.publish.sheets             # publish now from the existing warehouse
python -m src.pipeline                   # daily run: publishes automatically after the load
python -m src.pipeline --skip-publish    # full run without touching the Sheet
```

The cron job does not change: the daily `python -m src.pipeline` now ends with the publish step.

In GitHub Actions the same variable comes from the GitHub Secret `GCP_SA_KEY` (see `docs/orchestration.md`), so no key file is ever written to disk.

**Failure behaviour:** if `DASHBOARD_SHEET_ID` is empty the step is skipped (log line only). If publishing fails (no key, Google unreachable), the run still finishes OK, a **WARNING** alert is sent to Discord, and the dashboard keeps yesterday's data until `python -m src.publish.sheets` is re-run.

## Looker Studio

1. lookerstudio.google.com → **Create → Data source → Google Sheets**, choose the Sheet and one tab (keep "Use first row as headers"). Repeat for each tab you need.
2. In each data source, check that `snapshot_date` has type **Date** and that the numeric columns are **Number**.
3. Set **Data freshness** to a few hours: the Sheet changes once a day (~21:15).
4. Suggested pages: current state (`rank_distribution`, `tr_thresholds` on the latest date), daily evolution (`daily_summary`, `tr_thresholds` over time), playstyle (`playstyle_by_rank`), 2023 vs. now (`progression_by_rank`, `rank_transitions`), countries (`country_summary`).
5. Sharing the report: the data sources read only aggregate tabs, so sharing with "owner's credentials" exposes nothing at player level.

**Limits:** a Google Sheet holds at most 10 million cells. The per-snapshot tables grow by about 20 rows per day, so this lasts for years; the full fact table must never be published here.
