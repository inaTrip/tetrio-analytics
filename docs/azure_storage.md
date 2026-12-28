# Azure storage and unattended daily runs

The storage account was deployed in **Poland Central** under Azure for
Students, using Standard Hot LRS Blob Storage with anonymous access disabled.
Spain Central was denied by the subscription's allowed-regions policy. Poland
Central is an eligible EU region; use the same region for later cloud services
if available. This choice is based on eligibility and cost, not a verified
regional carbon-intensity ranking. Keep the student spending limit enabled.

The Python implementation is tested with a fake Blob container, including a
fresh working directory on a second run. Live Entra authentication, cloud
uploads and the GitHub Actions run must still be verified.

## Data layout

A single private container holds these keys:

- `raw/tetrio/leaderboard_YYYY-MM-DD.json`: minimised daily JSON (UTC date).
- `raw/tl_data/tl-data-09-2023.csv`: one-off Kaggle baseline.
- `curated/player_snapshots.parquet`, `curated/players.parquet`,
  `curated/player_progression.parquet`: rebuilt after every successful run.
- `warehouse/tetrio.duckdb`: interim private copy of the rebuilt local
  warehouse, until the Azure SQL integration is ready.

Azure mode restores all known raw files before ingestion and processing.
The raw files already in Azure are authoritative. A normal run refuses to
silently import local-only history; the explicit seed option below is needed
for reviewed historical files. A successful full fetch replaces the blob for
the same UTC date; other dates are preserved. Reloading a raw file uses a
temporary local file to prevent a failed download replacing valid data.
Unknown raw blob layouts fail rather than silently omit history.

The local transformation and DuckDB integrity checks run before the curated
and warehouse uploads. Uploads are individually committed; Azure does not
provide one atomic transaction across these four derived blobs, so retry a
failed run before consuming the new outputs. Only one collector should write
to this container. Do not run cron, a local full pipeline and Actions against
the same container concurrently.

## Once: migrate existing historical data

Do this on the machine that has the team's real raw snapshots. Retain a local
backup and inspect the raw files first. Do not upload demo snapshots or
historical files that should have been removed for privacy reasons.

1. Install the [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli)
   and the Python dependencies (`pip install -r requirements.txt`).
2. Sign in with `az login` and select the student subscription with
   `az account set --subscription "Azure for Students"`. Use the correct
   tenant if the CLI asks. Assign the signed-in user **Storage Blob Data
   Contributor**, scoped to the storage account for setup or to the container
   when possible. Keep shared-key and anonymous access disabled.
3. Add the following to the ignored local `.env` file:

   ```dotenv
   STORAGE_BACKEND=azure
   AZURE_STORAGE_ACCOUNT_URL=https://YOUR_ACCOUNT.blob.core.windows.net
   AZURE_STORAGE_CONTAINER=tetrio-data
   ```

4. If the machine has the historical snapshots, run:

   ```bash
   python -m src.pipeline --seed-local-history --skip-fetch
   ```

   Existing cloud blobs are **not overwritten by the seed**. This command
   builds the outputs without fetching another leaderboard. If no historical
   snapshots exist anywhere, skip this command and use the first full Actions
   run instead. If the 2023 baseline is absent too, configure the Kaggle token.
5. Check the private container in the Azure portal. Confirm the full history,
   all three Parquet files and the DuckDB file are present. Do not commit any
   raw data or credentials to Git.

Afterwards, use `STORAGE_BACKEND=local` for offline development; the
standalone ingestion/transformation commands remain local-only. A cloud
pipeline can also be run manually with `STORAGE_BACKEND=azure` but should
not overlap with the scheduled runner.

## Configure GitHub Actions (one-time, no secret keys)

1. In Azure, create a **user-assigned managed identity** in the project
   resource group, with an allowed region (Poland Central if supported).
   Alternatively use an Entra application if university tenant permissions
   permit it. Do not create a long-lived client secret.
2. On the identity, add a federated credential for GitHub Actions:
   organization/owner `inaTrip`, repository `tetrio-analytics`, entity type
   **Branch**, branch `main`. The usual issuer is
   `https://token.actions.githubusercontent.com` and audience is
   `api://AzureADTokenExchange`.
3. On the **private container**, use Access control (IAM) to assign
   **Storage Blob Data Contributor** to this managed identity. Do not grant
   Owner, Contributor or subscription-wide roles just to upload blobs. The
   manual user and Actions identity are separate.
4. The repository administrator adds these in **Settings → Secrets and
   variables → Actions**. The account URL and container name are configuration,
   not keys; keep tokens and the webhook secret.

   | Repository secrets | Value |
   |---|---|
   | AZURE_CLIENT_ID | Managed identity client ID (not principal/object ID) |
   | AZURE_TENANT_ID | Tenant ID of the managed identity |
   | KAGGLE_API_TOKEN | Existing Kaggle API token if baseline is not yet stored |
   | ALERT_WEBHOOK_URL | Optional existing Discord webhook |

   | Repository variables | Value |
   |---|---|
   | AZURE_STORAGE_ACCOUNT_URL | HTTPS account Blob endpoint |
   | AZURE_STORAGE_CONTAINER | tetrio-data |
   | AZURE_PIPELINE_ENABLED | Initially false or unset |
   | TETRIO_USER_AGENT | Optional custom identifying User-Agent |

   The workflow uses OIDC and only data-plane operations; Azure Login is
   configured to support an identity without subscription-wide access.
   Reference: [Microsoft's OIDC guide](https://learn.microsoft.com/azure/developer/github/connect-from-azure-openid-connect).
5. After merging this PR, go to **Actions → Daily TETR.IO pipeline (Azure) →
   Run workflow**, using `main`. Leave `skip_fetch` off for the first full
   live run; an optional rebuild-only run works after history exists.
6. Confirm the tests, login and pipeline steps finish successfully. Verify the
   actual blob dates and the warehouse row counts. Then disable the old cron
   collector and set `AZURE_PIPELINE_ENABLED=true`. The scheduled job runs at
   20:07 UTC daily (21:07 in Spain in winter, 22:07 in summer); manually
   dispatch it if a scheduled run is missed. No PC has to remain on.
   A failed workflow must be investigated the same day because historical API
   data cannot be recovered later.

## Cost and known limitations

The recorded raw growth is about 11.6 MB per day (~0.35 GB for 30 days, or
~4.2 GB for a year), excluding curated files, DuckDB and retained deleted
versions. Hot LRS has capacity and request charges, and repeated full history
downloads can add transfer charges. Use the
[official Blob pricing calculator](https://azure.microsoft.com/pricing/details/storage/blobs/)
and [Azure Pricing Calculator](https://azure.microsoft.com/pricing/calculator/)
for the actual account's current region and transaction/transfer quantities;
do not assume unlimited free storage. The student credit/free allowance is
separate. Check Cost Management after the first real run. No VM or always-on
compute resource is required for this workflow.

The current implementation uses full refresh and one private DuckDB blob.
Azure SQL Database (#13) and cold-tier lifecycle/retention automation are
separate work. Do not move raw blobs to offline Archive while full refresh
still needs immediate access. For a privacy deletion, stop writers, update the
authoritative cloud raw files AND cached copies, rebuild derived files and
account for any soft-deleted blobs. Never reseed obsolete data. Do not publish
player-level data as public GitHub artifacts.
