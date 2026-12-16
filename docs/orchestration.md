# Orchestration Plan

How the TETR.IO pipeline is scheduled to run every day: what runs today, what it will be replaced by, and why.

## 1. Why the pipeline must run daily

The TETR.IO API only exposes the **current** state of the leaderboard and keeps no daily history. A snapshot that is not taken on a given day **can never be recovered later**: there is no backfill. The progression analysis (TR, rank and playstyle over time) depends entirely on the pipeline running every day.

## 2. What one run does

A run is a single command, `python -m src.pipeline`, which executes the stages in a fixed order. Each stage only starts if the previous one succeeded.

| Order | Stage | Module | Output | Typical duration |
|---|---|---|---|---|
| 1 | Ingestion D2 (one-off) | `src/ingestion/kaggle_loader.py` | `data/raw/tl_data/` (skipped if present) | < 1 s |
| 2 | Ingestion D1 (daily) | `src/ingestion/tetrio_api.py` | `data/raw/tetrio/leaderboard_YYYY-MM-DD.json` | ~7 min (361 pages at 1 request/s) |
| 3 | Processing + quality + integration | `src/transformation/`, `src/quality/` | `data/curated/*.parquet` | ~1 s |
| 4 | Load | `src/load/warehouse.py` | `data/warehouse/tetrio.duckdb` | ~1 s |

Figures measured on the first full run (22 Nov 2026): 36,094 players, 361 pages, 420 s in total.

**Properties that make it safe to schedule:**

- **Idempotent:** the curated layer and the warehouse are rebuilt from all raw files, and the daily raw file is overwritten if the run is repeated on the same day. Running twice never creates duplicates.
- **Atomic writes:** the raw JSON is written to a temporary file and then renamed; the warehouse is rebuilt inside one transaction. A failed run leaves the previous valid state untouched.
- **Clear exit status:** the pipeline returns exit code `0` on success and `1` on failure, which any scheduler can use to detect failures.
- **Self-throttled:** the API rate limit (about 1 request/s) and retries on HTTP 429/5xx are handled inside the ingestion code, not by the scheduler.

## 3. Current solution: cron on a local machine (interim)

Configuration: [`orchestration/crontab.txt`](../orchestration/crontab.txt)

```cron
7 21 * * * cd <repo> && PATH=<repo>/.venv/bin:/usr/bin:/bin ./.venv/bin/python -m src.pipeline >> logs/cron.log 2>&1
```

- Runs every day at 21:07 (Europe/Madrid). Minute 7 avoids the moment when many scheduled jobs start at once.
- Output and early errors go to `logs/cron.log`; the pipeline's own log goes to `logs/pipeline.log`.
- Tested with an empty environment (`env -i`) to reproduce cron's minimal environment.

**Why this first:** it took minutes to set up and started collecting daily snapshots immediately, which matters because missed days cannot be recovered (Section 1).

**Limitations:** it only runs while the machine is on and awake; it depends on one personal computer; there is no built-in alerting on failure.

## 4. Options compared

| Criterion | cron (local) | GitHub Actions (scheduled workflow) | Apache Airflow | Azure Container Apps scheduled job |
|---|---|---|---|---|
| Cost | Free | Free within the plan's included minutes (~7 min/day ≈ 210 min/month) | Server or managed service cost | Small; pay per execution |
| Reliability | Low: needs the machine on | High: runs on GitHub's servers | High, if operated well | High |
| Operational burden | Very low | Low: one YAML file in the repo | High: scheduler, workers, metadata DB | Medium: IAM, container image |
| Dependency handling | None (one command) | Steps within a job | Full DAGs, retries per task | None (one job) |
| Failure notification | None | Built-in e-mail on failure | Built-in | Via Azure Monitor |
| Lock-in | None | GitHub | None (open source) | Azure |
| Environmental footprint | Machine must be awake at run time | Runner exists only during the run | Always-on scheduler and workers | Scales to zero between runs |
| Fit for this project | Interim | **Target** | Overkill for one daily job | Good alternative if fully on Azure |

Service names, free quotas and limits may have changed; check the providers' current documentation before relying on them.

## 5. Target solution: GitHub Actions + cloud storage

A scheduled GitHub Actions workflow will run the same command every day on GitHub's servers, independently of any personal computer.

**Key design constraint:** the GitHub Actions runner is **temporary**: its disk is deleted when the job ends. The pipeline must therefore read its previous state from, and write its results to, **persistent cloud storage** (planned: Azure Blob Storage for the raw and curated layers, Azure SQL Database as the cloud warehouse), using the local `data/` folder only as working space. Restore the complete required raw history before integration; simply uploading the latest snapshots would lose history on the next ephemeral runner.

**Planned workflow** (not active yet; it will live in `.github/workflows/daily_pipeline.yml`):

```yaml
name: Daily pipeline

on:
  schedule:
    - cron: "7 20 * * *"      # 20:07 UTC = 21:07 Madrid (winter time)
  workflow_dispatch:           # also allows a manual run from the GitHub UI

jobs:
  run-pipeline:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      id-token: write          # federated Azure login (OIDC)
    timeout-minutes: 30        # a normal run takes ~7 min
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install -r requirements.txt
      - run: pytest            # do not run the pipeline if the code is broken
      - uses: azure/login@v2
        with:
          client-id: ${{ secrets.AZURE_CLIENT_ID }}
          tenant-id: ${{ secrets.AZURE_TENANT_ID }}
          subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}
      - run: python -m src.pipeline
        env:
          KAGGLE_API_TOKEN: ${{ secrets.KAGGLE_API_TOKEN }}
          TETRIO_USER_AGENT: ${{ vars.TETRIO_USER_AGENT }}
          STORAGE_BACKEND: azure
          AZURE_STORAGE_ACCOUNT_URL: ${{ vars.AZURE_STORAGE_ACCOUNT_URL }}
          AZURE_STORAGE_CONTAINER: ${{ vars.AZURE_STORAGE_CONTAINER }}
          AZURE_SQL_SERVER: ${{ vars.AZURE_SQL_SERVER }}
          AZURE_SQL_DATABASE: ${{ vars.AZURE_SQL_DATABASE }}
```

Notes:

- GitHub cron schedules are written in **UTC**: the hour must be adjusted when Spain changes between winter and summer time.
- Use [Azure Login with OIDC](https://learn.microsoft.com/en-us/azure/developer/github/connect-from-azure-openid-connect) and a least-privilege federated Entra identity scoped to the trusted workflow, rather than a long-lived service-account key. Kaggle tokens and any necessary credentials belong in **GitHub Secrets**, not the repository. Do not grant the workflow subscription-wide Owner access.
- The example is illustrative: the Azure loader, proposed environment variables, Python/ODBC dependencies, identity permissions and SQL network access must be implemented and tested before enabling the workflow. Confirm the student subscription allows the chosen identity and resources. Keep storage private and do not open database access to all IP addresses just to support CI.
- Scheduled workflows can start several minutes late when GitHub is busy; this does not matter for one daily snapshot.

**Migration steps:**

1. Confirm Azure for Students access, keep the student spending limit, and create a resource group, private Blob Storage container and Azure SQL free-tier serverless database if eligible. Choose a supported EU region and configure least-privilege storage/database identities.
2. Add configurable Azure storage and a cloud warehouse loader, preserving local DuckDB. Restore raw history before each ephemeral run and persist raw/curated output; check warehouse fact counts against staged rows.
3. Configure the federated identity, minimal SQL network access and workflow secrets/variables. Verify the needed driver is available on the runner.
4. Add the workflow file and trigger it once manually (`workflow_dispatch`).
5. After a few successful daily runs, remove the cron job.

## 6. Failure handling and monitoring hooks

- Any exception stops the run and is logged with its full traceback (`log.exception` in `src/pipeline.py`); the process exits with code `1`.
- Temporary API errors (HTTP 429/5xx, network errors) are retried up to 5 times with increasing waits before the run fails.
- The alerting design (which conditions notify the team, and through which channel) is described in the logging and alerting design document; `src/pipeline.py` already contains the hook where alerts will be sent.

## 7. Environmental impact

One run per day uses about 7 minutes of compute, most of it waiting between API requests rather than processing. The target solution uses compute only while the job runs (no always-on server), and the daily batch is the lowest frequency that still captures every daily snapshot. Running more often would multiply API calls and energy use without adding information, because the analysis is based on daily progression.
