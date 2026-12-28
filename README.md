# TETR.IO Player Progression Analytics

Data Engineering (34623) – Universidad San Jorge – Semester Project

## Overview

A daily data pipeline that snapshots the complete TETR.IO Tetra League leaderboard, integrates it with a historical snapshot of the same players (September 2023), and loads the result into a data warehouse to analyse how players progress over time and which playstyle metrics distinguish the rank tiers.

The TETR.IO API only exposes the *current* state of each player, so the daily snapshots are the only way to build this history.

## Team

| Member | Role |
|---|---|
| Eduardo Lázaro Esperón | Platform & Cloud Lead |
| Hermes Benito Andrés | Orchestration & Quality Lead |
| Mariano Latre López | Delivery & Presentation Lead |
| All members (shared) | Ingestion & Storage |

Roles define ownership of tasks only; every member can explain the whole project.

## Datasets

| # | Dataset | Source | Update | Join key |
|---|---|---|---|---|
| D1 | Tetra League leaderboard | [TETR.IO public API](https://tetr.io/about/api/) | Daily snapshot | `_id` |
| D2 | TETR.IO Player data (Sep 2023) | [Kaggle](https://www.kaggle.com/datasets/inferno2332/tl-data) | Static, one-off load | `id` |

A third dataset (Kaggle "Tetr.io Top Players Replays") was evaluated and discarded: it has no player identifier and only covers the top rank tier. See `docs/checkpoints/`.

## Pipeline

```mermaid
flowchart LR
    A[TETR.IO API] -->|daily, paginated| R1[raw JSON<br/>data/raw/tetrio]
    K[Kaggle CSV 2023] -->|one-off| R2[raw CSV<br/>data/raw/tl_data]
    R1 --> T[processing +<br/>quality checks]
    R2 --> T
    T --> C[curated Parquet<br/>data/curated]
    C --> W[(DuckDB warehouse<br/>star schema)]
    W --> Q[queries / dashboard]
    S([cron, daily 21:07]) -.runs.-> A
```

| Stage | Code | Output |
|---|---|---|
| Ingestion | `src/ingestion/` | `data/raw/` |
| Processing + quality | `src/transformation/transform.py`, `src/quality/checks.py` | – |
| Integration | `src/transformation/integrate.py` | `data/curated/*.parquet` |
| Load (star schema) | `src/load/warehouse.py`, `warehouse/*.sql` | `data/warehouse/tetrio.duckdb` |
| Logging | `src/monitoring/logger.py` | `logs/pipeline.log` |
| Scheduling | `orchestration/crontab.txt` | – |

Data, logs and secrets are not committed (see `.gitignore`); the pipeline recreates the data.

## Cloud deployment (Azure for Students)

Local mode remains the default. Optional Azure mode restores raw history, executes the same ETL and persists raw, curated and DuckDB data privately in Blob Storage.

- **Azure Blob Storage** for persistent raw JSON/CSV and curated Parquet (Python SDK).
- **Azure SQL Database** (General Purpose serverless, free tier if available for the student subscription) for the same four star-schema tables and analytical queries.
- **GitHub Actions** workflow for daily scheduling with Entra OIDC; configure and verify a manual run before enabling scheduled execution.
- A dashboard based on the warehouse or its exported aggregates, without requiring a paid sharing licence.

We aim for zero out-of-pocket cost using the [Azure for Students offer](https://azure.microsoft.com/en-us/free/students), subject to account eligibility and service limits. The storage account and private container were created by the team; the code has passed simulated-storage tests, but live Azure access and the first workflow run are not yet verified (issues [#12](https://github.com/inaTrip/tetrio-analytics/issues/12) and [#13](https://github.com/inaTrip/tetrio-analytics/issues/13)). See the [Azure setup and migration guide](docs/azure_storage.md), [architecture](docs/architecture.md) and [orchestration](docs/orchestration.md).

## Setup

Requires **Python 3.12**.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Then open `.env` and set `KAGGLE_API_TOKEN` (kaggle.com → Settings → API). Never commit `.env`.

## Run

```bash
python -m src.pipeline                  # full run: fetches today's snapshot (~7 min)
python -m src.pipeline --skip-fetch     # rebuild from existing raw files (seconds)
pytest                                  # unit tests
python -m notebooks.explore_warehouse   # example analytical queries
```

## Documentation

| Document | Content |
|---|---|
| [`docs/orchestration.md`](docs/orchestration.md) | Daily schedule, options compared, migration plan |
| [`docs/azure_storage.md`](docs/azure_storage.md) | Cloud storage setup, historical migration and Actions configuration |
| `docs/architecture.md` | Lifecycle mapping, architecture and cluster design |
| `docs/monitoring.md` | Logging and alerting design |
| [`docs/checkpoints/`](docs/checkpoints/) | Checkpoint status updates |
| [`docs/ai_usage_disclosure.md`](docs/ai_usage_disclosure.md) | How AI was used to build this project |
