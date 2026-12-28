# Scalability Analysis

What happens to the pipeline when the raw data volume (rows) is multiplied by **×10, ×100, ×1,000 and ×10⁶**: which component breaks first at each scale, why, and what we would change. The figures are based on **measurements of the real pipeline** and on a **reproducible benchmark**, not on guesses. The cost of each scenario on a cloud provider is estimated separately in `docs/cloud_cost.md`.

## 1. Scope and definitions

- **Raw data volume (rows)** = the number of player rows in one daily snapshot. Today: **~35,900 rows/day**. "×10" therefore means ~359,000 rows per day, and so on.
- The pipeline **keeps history**: every day adds one snapshot. So two kinds of growth matter:
  - **Daily volume** (rows per day), which the scale factors multiply.
  - **Accumulated history** (rows per day × days). We use a **one-year horizon** (365 snapshots) as the reference.
- The analysis covers every stage: ingestion, raw storage, processing and integration, warehouse load, storage of the warehouse, orchestration and monitoring.

## 2. Method

### 2.1 Measurements from production

The daily cron job has run **24 times in a row** (22/11/2026 to 15/12/2026) without a failure. Every run logs its figures (`logs/pipeline.log`), from which the baseline below is taken.

### 2.2 Benchmark

`notebooks/scalability_benchmark.py` generates synthetic snapshots with the **same structure and file size** as the real API files (~11.6 MB per day), runs the **real** processing, integration and load code on 12, 24, 48 and 96 days of history, and measures time and peak memory. It works in a temporary folder and never touches `data/`.

```bash
python -m notebooks.scalability_benchmark --days 12 24 48 96
```

Results (Linux container, 2 vCPU, 8 GB RAM):

| Days of history | Rows processed | Processing + integration (s) | Load (s) | Total (s) | Peak memory (MB) | Parquet (MB) | DuckDB (MB) |
|---|---|---|---|---|---|---|---|
| 12 | 477,197 | 6.2 | 3.0 | 9.2 | 540 | 26 | 53 |
| 24 | 909,197 | 12.2 | 6.4 | 18.6 | 761 | 48 | 149 |
| 48 | 1,773,197 | 22.8 | 10.6 | 33.4 | 1,207 | 93 | 283 |
| 96 | 3,501,197 | 46.2 | 22.6 | 68.8 | 2,033 | 181 | 552 |

**Findings:**

1. **Time grows linearly with the rows processed:** doubling the history doubles the time.
2. **Peak memory grows linearly too:** about **0.3 GB fixed + 0.49 GB per million rows**, because pandas holds the whole history in memory during the full refresh.
3. **Calibration with production:** the real run of 15/12 processed 906,844 rows in **14 s** on the team's Mac, versus 18.6 s in the container. We use the production figure, **15.4 s per million rows**, for the estimates.
4. **The DuckDB file grows faster than the data** when the warehouse is rebuilt in the same file every day: a fresh build takes ~110 bytes/row, but the production file is at ~230 bytes/row after 24 rebuilds, because freed space is not returned to the disk. This is a side effect of the full-refresh design.

### 2.3 Other measurements on real data

| Measure | Value | Why it matters |
|---|---|---|
| Raw JSON per row | **323 bytes** (11.57 MB / 35,812 rows) | Raw storage per scale |
| gzip compression of a raw file | **27%** of the original size (3.1 MB) | Cheapest storage saving |
| Parquet (curated) per row | **63 bytes** | Columnar storage is ~5× smaller than raw JSON |
| Players present on two consecutive days | 35,422 of ~35,800 (98.8%) | The population is very stable |
| Rows where *any* value changed from one day to the next | **62%** | Storing only changes would save ~38%, not more (ratings drift daily even for inactive players) |
| Players who played that day (`games played` changed) | **26%** | The real "activity" signal is a quarter of the rows |

## 3. Baseline (×1, measured)

| Stage | Value |
|---|---|
| Rows per day | ~35,900 |
| API pages per run | ~359 (100 players per page) |
| Ingestion time | ~455 s (**1.27 s per page**: ~1 s required pause + request time) |
| Processing, integration and load | ~14 s for 907k rows (24 days of history) |
| Total run time | ~468 s, of which **97% is waiting for the API** |
| Raw storage | 11.6 MB/day, ~4.2 GB/year (1.1 GB/year compressed) |
| Variability | One run (06/12) took 764 s because of API retries: still within the 900 s alert threshold |

## 4. How each component scales

| Component | What its cost depends on | Growth |
|---|---|---|
| **Ingestion** | Pages to fetch = daily rows / 100, at ~1.27 s per page because of the API rate limit | Linear in daily rows; **cannot be parallelised** without breaking the API rules |
| **Raw storage** | Daily rows × days kept | Linear in rows and in time |
| **Processing (full refresh)** | **All history** is re-read and re-processed every day | Linear in history per run, so the **total work grows quadratically** with the number of days |
| **Memory** | The full history is held in pandas | Linear in history: the first hard limit of a single machine |
| **Warehouse load (full refresh)** | All history reloaded every day | Same as processing |
| **Queries / dashboard** | Rows scanned per query | Linear unless the data is partitioned by date |

## 5. Scenarios

Estimates per scale, using the constants measured above. "History, 1 year" = 365 daily snapshots.

| Scale | Rows/day | API pages/day | Ingestion time/day | Raw/day (gzip) | Raw/year (gzip) | History rows, 1 year | Full refresh after 1 year: time / memory | Incremental (one day only): time / memory | Warehouse after 1 year (DuckDB / Parquet) |
|---|---|---|---|---|---|---|---|---|---|
| **×1** (today) | 35,900 | 359 | 8 min | 11.6 MB (3.1 MB) | 1.1 GB | 13 M | 3 min / **6.7 GB** | 1 s / 0.3 GB | 1.4 GB / 0.8 GB |
| **×10** | 359,000 | 3,590 | **76 min** | 116 MB (31 MB) | 11 GB | 131 M | 34 min / **65 GB** ✗ | 6 s / 0.5 GB | 14 GB / 8 GB |
| **×100** | 3.6 M | 35,900 | **12.6 h** | 1.2 GB (312 MB) | 114 GB | 1.3 B | 5.6 h / 640 GB ✗ | 55 s / 2.1 GB | 144 GB / 83 GB |
| **×1,000** | 36 M | 359,000 | **5 days** ✗ | 11.6 GB (3.1 GB) | 1.1 TB | 13 B | 2 days / 6.4 TB ✗ | 9 min / **18 GB** | 1.4 TB / 0.8 TB |
| **×10⁶** | 36 B | 359 M | **14 years** ✗ | 11.6 TB (3.1 TB) | 1.1 PB | 13 trillion | ✗ | 6 days / 17.6 TB ✗ | 1.4 PB / 0.8 PB |

✗ = not feasible on the current design (does not fit in one day or in one machine's memory).

## 6. Problems and proposed solution at each scale

### ×1 over time: the first problem appears even without growth

**Problem.** The full refresh holds the whole history in memory. At ~0.49 GB per million rows, the pipeline would need about **8 GB after ~14 months** and **16 GB after ~2.4 years** of daily snapshots, and the daily processing time grows every day. The DuckDB file also grows with every rebuild (Section 2.2, finding 4).

**Solution: incremental processing.**

- Process **only the new day's raw file**, append its rows to the curated layer, and update the warehouse with an **incremental load** (insert the new day's facts; update `dim_player` only for players whose username or country changed, which the SCD type 2 logic already detects).
- Store the curated layer **partitioned by date** (one Parquet file per day), so a day can be reprocessed alone if needed.
- Keep the full refresh as a **manual recovery tool**, for example after fixing a transformation bug.
- When a full rebuild is needed, build the warehouse into a **new file and swap it in**, instead of rebuilding inside the same file, because DuckDB does not always return freed space to the disk.

**Trade-off:** incremental logic is more complex (it must be idempotent: re-running the same day must not duplicate rows), but daily cost becomes constant (~1 s) instead of growing every day.

### ×10: ingestion becomes slow, full refresh becomes impossible

**Problems.**

- Ingestion takes **~76 minutes** per day. It still fits in a day, but every retry or slowdown makes it longer, and the cron job on a personal machine must stay awake for over an hour.
- A full refresh after one year would need ~65 GB of memory: **not possible on a laptop**.

**Solutions.**

- **Incremental processing** (above) becomes mandatory: one day is ~6 s and ~0.5 GB.
- **Compress raw files** (gzip, 27% of the size): 11 GB/year instead of 42 GB.
- **Move to the planned cloud setup:** scheduled GitHub Actions (or a cloud scheduler) so a long run does not depend on a laptop, and Cloud Storage for raw files.
- **Do not parallelise API requests:** the API rules ask for about one request per second; faster ingestion would have to be agreed with the data provider.

### ×100: one day of ingestion takes half a day

**Problems.**

- Ingestion takes **~12.6 hours** per day: a single bad night (API slow, network down) means the snapshot cannot be completed before the next one starts.
- One year of warehouse data is ~144 GB in DuckDB: beyond what is comfortable on a laptop and impossible to share with the dashboard users.

**Solutions.**

- **Ingestion that can resume:** save progress (the last pagination cursor) so a failed run continues where it stopped instead of starting over; split the daily job into chunks with checkpoints.
- **Ask the provider for a better access method:** a bulk export or a higher rate limit for this use case. At this scale, the source, not our code, is the bottleneck.
- **Cloud analytical storage** instead of a local DuckDB file: Parquet in Azure Data Lake Storage, partitioned by snapshot date, with Azure Synapse serverless SQL for selective reads. A managed distributed engine becomes appropriate for heavier transformations.
- **ELT instead of ETL:** land raw files in the cloud lake first and run transformations with a suitable distributed SQL or Spark engine.
- **Replace pandas** for the daily processing with an engine that does not need all data in memory (DuckDB SQL or Polars), so memory stays bounded.

### ×1,000: a daily snapshot is no longer possible through the public API

**Problems.**

- Fetching one snapshot takes **~5 days**. A daily snapshot through paginated requests is **impossible**.
- Even incremental processing of one day needs ~18 GB of memory in pandas.
- One year of raw data is ~1.1 TB compressed.

**Solutions.**

- **Change the ingestion model:**
  - receive **only the changes** (players who played or whose rating changed) instead of the full leaderboard every day, through a feed, webhook or change data capture agreed with the provider; or
  - lower the frequency for the full leaderboard (weekly) and capture changes daily.
  Our data shows only **26% of players play on a given day**, so a change feed of activity would be about a quarter of the volume; storing every changed rating would still be 62%.
- **Distributed or serverless processing:** SQL over Azure Synapse or a managed Spark cluster, reading partitioned Parquet from Azure Data Lake Storage.
- **Storage tiers:** recent data in the warehouse, older raw files in cold or archive storage (see the retention policy in `docs/architecture.md`).
- **Monitoring per chunk:** alerts on partial failures and on data freshness per partition, not only per run.

### ×10⁶: a thought experiment that changes the question

**Reality check.** ×10⁶ would mean **~36 billion player rows per day**: more than four times the world's population. The game cannot have that many players, so this scale only makes sense if the data becomes **finer-grained**, for example one row per **game** or per **piece placed** instead of one row per player per day (the replay dataset evaluated at Checkpoint 1 had ~100 rows per game).

**Problems.** Petabytes per year, a "snapshot" that would take years to download, and no single machine able to process even one day.

**Solutions.**

- **Streaming architecture:** events are published by the game servers to a message queue (e.g. Kafka or Azure Event Hubs) and processed continuously (e.g. Spark Structured Streaming or Azure Stream Analytics) instead of daily batches.
- **Lakehouse storage:** columnar files (Parquet) in object storage with a table format that supports partitioning, schema changes and time travel; hot data in the warehouse, the rest in cold tiers.
- **Aggregate early:** keep detailed events only for a short period and store daily aggregates per player for the long term. Most of our insights (playstyle by rank, progression) only need aggregates.
- **Sampling** for exploratory analysis.
- At this scale the main constraints are **cost and environmental impact**, not technology: storing everything forever is the expensive decision.

## 7. Architecture evolution

| Component | ×1 (today) | ×10 | ×100 | ×1,000 | ×10⁶ |
|---|---|---|---|---|---|
| Ingestion | Paginated API, 1 req/s | Same, ~76 min | Resumable, chunked; ask provider for more | Change feed / bulk export | Event streaming |
| Raw storage | Local JSON / optional Azure Blob | Compressed, Azure Blob | Azure Data Lake + lifecycle rules | Hot / cold / archive tiers | Lakehouse, short retention of detail |
| Processing | pandas, full refresh | pandas, **incremental** | DuckDB/Polars or SQL in warehouse (ELT) | Distributed (Spark) or serverless SQL | Stream processing |
| Warehouse | DuckDB file / planned Azure SQL | DuckDB (incremental) or Azure SQL | Synapse serverless over partitioned Parquet | Managed distributed SQL / Spark | Warehouse for aggregates + lakehouse |
| Orchestration | cron / target GitHub Actions | GitHub Actions / cloud scheduler | Scheduler with retries and checkpoints | Workflow orchestrator (e.g. Airflow) | Continuous streaming jobs |
| Monitoring | Run-level alerts + heartbeat | Same | Per-chunk progress, freshness | Per-partition freshness and volume | Lag and throughput of streams |

## 8. Environmental impact

- **Today the pipeline is mostly idle:** 97% of each run is waiting for the API, so energy use is dominated by the machine being awake, not by computation.
- **The full refresh wastes energy over time:** it re-processes all history every day, so the total work grows quadratically with the number of days. Incremental processing makes the daily work constant: it is the most effective change for both cost and footprint.
- **Storage is the long-term footprint:** compression (27% of the size) and moving old raw files to cold storage reduce it. At ×1,000 and beyond, deciding **what not to keep** (aggregates instead of all detail, shorter retention) matters more than any technical optimisation.
- **Cloud choices:** at the larger scales, serverless services that scale to zero between runs, and a region with a high share of carbon-free energy, avoid paying (and consuming) for idle capacity.

## 9. Limitations of this analysis

- **Linear extrapolation:** the benchmark measured up to 3.5 million rows. Far beyond that, other effects appear (disk speed, swapping, network), so estimates for ×1,000 and ×10⁶ are orders of magnitude, not precise figures.
- **Synthetic data:** the benchmark files have the real structure and size, but their values are random; real data compresses better and changes less.
- **The API rate limit is assumed constant.** In practice a data provider would offer a different access method at large scales.
- **Hardware differences:** the benchmark ran in a 2-vCPU container; production timings come from the team's laptop and were used for the estimates.
- **Change rates (26% / 62%) come from one pair of consecutive days;** they should be confirmed over more days.

## 10. Conclusions

1. **The first bottleneck is not the data volume but our full-refresh design:** even at today's scale it would exceed a laptop's memory in about 14 months. **Incremental processing** is the next technical improvement, independent of growth.
2. **At ×10 and ×100 the bottleneck is the source:** the API rate limit makes ingestion take hours. Code optimisation cannot fix this; a different access method agreed with the provider can.
3. **At ×1,000 a daily full snapshot is impossible:** the design must move to capturing changes, and processing must move to the cloud (ELT in a partitioned warehouse or distributed processing).
4. **×10⁶ only makes sense with finer-grained data** and requires a streaming architecture; at that point the key decisions are what to store and for how long.
