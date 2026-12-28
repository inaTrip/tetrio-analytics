# Architecture and Data Lifecycle

How data flows through the TETR.IO pipeline, which component handles each stage of the data lifecycle, and why the solution runs on a single node today.

## 1. Data lifecycle mapping

The course defines six stages: Generation → Ingestion → Storage → Processing → Analysis → Archival/Deletion. Each stage has an explicit process in this project:

| Stage | What happens in this project | Code / location | Frequency |
|---|---|---|---|
| **1. Generation** | TETR.IO's game servers produce each player's Tetra League statistics (TR, rank, APM, PPS, VS…). The 2023 baseline was produced once by the author of the Kaggle dataset. | External (TETR.IO, Kaggle) | Continuous / once |
| **2. Ingestion** | Paginated download of the complete leaderboard (100 players per page, 1 request/s, retries on HTTP 429/5xx). One-off download of the 2023 CSV through the Kaggle CLI. Data minimisation: only ID, username, country and league statistics are kept. | `src/ingestion/tetrio_api.py`, `src/ingestion/kaggle_loader.py` | Daily / once |
| **3. Storage** | Three layers: **raw** (one JSON file per day, unchanged API output), **curated** (cleaned and integrated Parquet tables), **warehouse** (star schema in DuckDB). | `data/raw/`, `data/curated/`, `data/warehouse/` | Daily |
| **4. Processing** | Flattening of the nested JSON, common schema for both sources, sentinel values (`-1`) to null, types and text normalisation, quality checks (no ID, duplicates, invalid TR), join of 2023 and today on `player_id`, SCD type 2 for players, load into the star schema. | `src/transformation/`, `src/quality/`, `src/load/`, `warehouse/*.sql` | Daily |
| **5. Analysis** | SQL queries on the star schema (rank distribution, TR progression, playstyle per rank); daily sanity check; dashboard planned. | `warehouse/queries.sql`, `notebooks/explore_warehouse.py`, `notebooks/check_daily.py` | On demand / daily |
| **6. Archival / Deletion** | Retention policy and deletion process (Section 1.2). | Policy (see below) | Periodic |

### 1.1 Pattern: ETL with a raw landing layer

Raw data is **stored first, unchanged**, then transformed, and only the transformed result is loaded into the warehouse. The warehouse therefore never receives untransformed data (ETL), while the raw layer keeps the original API output so any day can be reprocessed if a transformation bug is found. This matters because the API keeps no history: the raw files are the only copy of each day.

### 1.2 Archival and deletion policy

| Data | Retention | Reason |
|---|---|---|
| Raw daily JSON (~11.6 MB/day) | Kept for the whole project; after 90 days, compressed (gzip) and moved to cold storage once the cloud migration is done | Only copy of each day; needed to rebuild the curated layer |
| 2023 Kaggle CSV | Kept (static, 6.3 MB) | Baseline of the progression analysis |
| Curated Parquet and warehouse (DuckDB / planned Azure SQL) | Not archived by the pipeline: rebuilt from raw on every run | Derived data; full refresh makes it reproducible |
| Logs | 30 days | Enough to investigate incidents |

**Deletion on request (GDPR).** Usernames, countries and activity over time are personal data. To delete one player:

1. Remove the player's records from every raw JSON file (and from the 2023 CSV).
2. Run the pipeline: the full refresh removes the player from the active curated tables and warehouse. In the planned Azure deployment, update the corresponding private blobs and cloud tables as well; account for blob versions, soft-delete retention and database backups in the deletion policy.

Status: the retention policy and the deletion process are **defined but not automated yet**; log rotation and raw compression are planned with the cloud migration.

## 2. Architecture

```mermaid
flowchart LR
    subgraph Sources
        A[TETR.IO API<br/>leaderboard]
        K[Kaggle CSV<br/>Sep 2023]
    end
    subgraph Pipeline["Pipeline - one node, Python 3.12"]
        I[Ingestion<br/>paginated, rate-limited]
        R[(Raw layer<br/>JSON / CSV)]
        P[Processing +<br/>quality checks]
        C[(Curated layer<br/>Parquet)]
        W[(Warehouse<br/>DuckDB star schema)]
    end
    S([cron 21:07 daily]) -.triggers.-> I
    A --> I
    K --> I
    I --> R --> P --> C --> W
    W --> Q[SQL queries<br/>dashboard]
    I & P & W -.-> L[logs/pipeline.log]
```

| Component | Technology | Why |
|---|---|---|
| Language | Python 3.12 | Course requirement; pandas, requests and DuckDB clients available |
| Raw storage | JSON files | Keeps the exact API response; simple to reprocess |
| Curated storage | Parquet | Columnar, compressed, typed; read directly by DuckDB and portable to Azure Blob Storage / Synapse |
| Warehouse | DuckDB (current); Azure SQL Database (planned) | See Section 4 |
| Scheduling | cron (interim) → GitHub Actions | See `docs/orchestration.md` |
| Monitoring | Python logging to file | See `docs/monitoring.md` |

### 2.1 Hybrid deployment (Azure for Students)

The optional Azure storage path is implemented and tested with fake cloud storage; live uploads and the first GitHub Actions run remain pending. A private Blob container preserves raw history and curated files, along with an interim copy of the DuckDB warehouse. The runner restores raw history, executes the existing pipeline and checks staged/fact row counts before publishing the outputs. Loading the star schema into Azure SQL Database using a Python database driver is still planned (#13). See [Azure setup](azure_storage.md).

```mermaid
flowchart LR
    S([GitHub Actions daily]) -.triggers.-> P[Python ETL + quality checks]
    T[TETR.IO API] --> P
    K[Kaggle 2023] --> P
    B[(Azure Blob Storage<br/>raw history)] --> P
    P --> B
    P --> C[(Azure Blob Storage<br/>curated Parquet)]
    P --> D[(DuckDB<br/>runner working file)]
    D --> DB[(Private Blob<br/>DuckDB copy)]
    C -. planned .-> L[Python warehouse load]
    L -. planned .-> W[(Azure SQL Database<br/>four star-schema tables)]
    W --> Q[SQL queries / dashboard]
```

The storage region is Poland Central: Spain Central was blocked by the student policy; no region-specific emissions claim has been verified. The student subscription is intended to provide a cost-controlled proof of concept rather than an always-on production deployment. Use the standard Azure for Students offer, retain its spending limit, avoid upgrading to pay-as-you-go, and confirm the free Azure SQL Database option with automatic pausing at its monthly limit. Use a single supported EU region for storage and SQL where available, private containers, and minimum database and storage access. Choose the specific region after checking subscription availability, data residency and environmental evidence. No secrets, connection strings or access tokens belong in Git.

### Current volumes (measured)

| Measure | Value |
|---|---|
| Players per daily snapshot | ~36,000 |
| API pages per run | ~360 |
| Run time | ~450 s (ingestion ~99%, processing and load ~2 s) |
| Raw size per day | ~11.6 MB |
| Growth per year | ~13 million fact rows, ~4.2 GB of raw JSON |

## 3. Cluster design

**Decision: a single node is enough today.**

- **The bottleneck is the API, not computation.** About 99% of the run is spent waiting between API requests (rate limit of about 1 request/s). Adding machines would not make ingestion faster: the API usage rules ask for about one request per second, so spreading requests over several machines would break the rules rather than speed up a compliant pipeline. It would only add cost and complexity.
- **Processing is tiny.** Cleaning, integrating and loading ~117,000 rows takes about 2 seconds and fits easily in memory.
- **A cluster has a cost.** Distributed processing (e.g. a Spark cluster) adds infrastructure to operate, network transfer between nodes and always-on resources, with no benefit at this volume.

**When this stops being true** (detailed in the scalability analysis):

| Growth | First problem | Direction |
|---|---|---|
| Months of daily snapshots | Full refresh reprocesses all history every day | Incremental loads (process only the new day) |
| ×10 rows | Sequential ingestion would take over an hour | Parallel requests, if the API allows them |
| ×1,000 and beyond | Data no longer fits in one machine's memory; DuckDB file grows to hundreds of GB | Partitioned Azure Data Lake Storage / Blob Storage with Azure Synapse serverless SQL for analytical scans, or distributed processing (Spark); incremental loads become essential |

The preferred path is **scaling up, then managed distributed analytics**, rather than running our own cluster. Azure SQL Database is sufficient for the project-scale star schema; at much larger analytical volumes, partitioned Parquet with Azure Synapse serverless SQL (or Spark for heavy transformation) is a proposed evolution, not something deployed today.

## 4. Warehouse choice

| Criterion | DuckDB (now) | Azure SQL Database (planned) | Azure Synapse serverless SQL (larger-scale option) |
|---|---|---|---|
| Cost | Free | Eligible free tier plus student credits; pause at free limit | Pay for data processed; storage billed separately |
| Setup / operation | `pip install`, one file | Managed database, Entra ID, Python database driver | Synapse workspace, storage, permissions and external tables |
| Analytical performance | Columnar, fast on one machine | Relational engine; adequate for our current fact/dimension tables | Distributed analytical scans over partitioned Parquet |
| Sharing / dashboard | Local file, one user | SQL queries and exported aggregates; dashboard choice independent | SQL endpoint over the data lake |
| Lock-in | Low | Azure / T-SQL | Azure / T-SQL external tables |
| Environmental footprint | No idle server | Serverless compute with auto-pause | Query-time compute; no dedicated pool needed |

**Decision (16 Dec 2026):** replace the earlier Google Cloud proposal with Azure for Students. The existing DuckDB implementation stays unchanged. Azure Blob Storage is the persistent raw/curated layer and Azure SQL Database is the cloud copy of the modeled warehouse, using its General Purpose serverless free offer if the subscription is eligible. Keep the four table names, grain and SCD type 2 behavior identical; place T-SQL adaptations in separate files so local SQL and tests still work. Unlike a distributed analytical warehouse, Azure SQL is a relational database and is selected for the current small workload, not for the largest theoretical scale.

The dashboard can use a free Python/web solution or exported aggregates; Power BI Desktop or another tool is optional, but do not assume that online report sharing is free. For the scalability and cloud cost analysis, use Azure services and prices at each scale, explaining when a partitioned data lake and Synapse/Spark would replace the small Azure SQL database. Do not extrapolate the student credit as a permanent production subsidy.

**Cost and eligibility sources (checked 16 Dec 2026):**

- [Azure for Students](https://azure.microsoft.com/en-us/free/students): eligible students get USD 100 in credit for 12 months without a credit card; access and renewal are subject to eligibility.
- [Azure SQL Database free tier](https://learn.microsoft.com/en-us/azure/azure-sql/database/free-tier): up to 100,000 vCore-seconds and 32 GB of database storage per month per eligible database; choose the option to pause when the free limit is reached. The smaller Students Starter offer does not support this database free tier.
- [Azure Pricing Calculator](https://azure.microsoft.com/en-us/pricing/calculator/): use actual service prices, region, assumptions and dates for the production estimates in `docs/cloud_cost.md`.

The student subscription and private storage container have been set up; the live cloud run, identity configuration for Actions, and SQL free-tier eligibility remain pending. The checkpoint reports document the earlier design as it stood when submitted.

## 5. Environmental impact

- **Batch once a day:** the lowest frequency that still captures every daily snapshot. More frequent runs would multiply API calls and energy use without adding information.
- **No always-on infrastructure:** the pipeline uses compute only while it runs (~7 minutes, mostly waiting); the planned GitHub Actions + serverless Azure SQL setup aims to minimise idle compute (the database may stay active until its configured auto-pause delay).
- **Storage growth is the main long-term cost:** ~4.2 GB of raw JSON per year. Compressing raw files and moving old ones to cold storage reduces both cost and footprint.
- **Data minimisation also reduces footprint:** fields that are not needed are never stored.
- **Cloud region:** prefer an eligible EU Azure region for both data residency and lower transfer between services; justify the final selection using available environmental evidence, regional service availability and pricing.
