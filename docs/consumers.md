# Data Consumers

Who could use the data produced by this pipeline, what each of them needs, how often, and how it is delivered. Draft: delivery mechanisms marked planned depend on the cloud migration (see `docs/orchestration.md`).

## 1. Consumers and delivery

| Consumer | What they need | How often | Delivery mechanism | Data level |
|---|---|---|---|---|
| **Players** | Where the population stands: players per rank, TR thresholds of each rank and how they move, average APM / PPS / VS per rank | Daily refresh, consulted on demand | **Public dashboard** (Looker Studio on a cloud service, *planned*); today the same figures come from `warehouse/queries.sql` | Aggregates only |
| **A single player about themselves** | Their own TR / rank history, which TETR.IO does not keep | On request | **Export on request** (CSV) after the person proves the account is theirs | Their own records only |
| **Tournament organisers** | Recent TR history of the players registered for an event, to seed brackets and enforce TR or rank caps (e.g. spot players who drop TR on purpose to enter a lower bracket) | Before each event (registration close) | **CSV export** for the list of `player_id`s they submit, under a written agreement on use and deletion | Identified, limited to registered players |
| **Community / stats sites** | History to build their own charts: rank distributions over time, progression curves, playstyle per rank | Weekly | **Parquet export** of the curated tables to a shared bucket (*planned*); later a read-only API if there is demand | Pseudonymised (salted hash instead of ID and username) |
| **The game's developers** | Health of the ranked system over time: rank inflation, how fast the thresholds move, share of decaying players, player retention since 2023 | Monthly | **Scheduled report** (PDF or dashboard snapshot sent by e-mail) | Aggregates only |
| **Project team and lecturers** | Everything: debug the pipeline, run new analyses, assess the project | Daily (team), at checkpoints (lecturers) | **Direct warehouse access** (DuckDB file today, Azure *planned*) and the alert channel | Full, including SCD type 2 history |

## 2. Access control: who sees what

The rule follows `docs/privacy.md`: the daily history is the value of the project and also its main privacy risk, so each consumer gets the least detailed level that still answers their need.

| Level | Content | Who | How it is enforced |
|---|---|---|---|
| **Public** | Aggregates per rank, country or date; no `player_id` or username; groups with fewer than 10 players are hidden | Anyone | Dashboard reads only aggregate views, not the fact table |
| **Pseudonymised** | Per-player rows with a salted hash instead of `player_id` and username; no country for groups under 10 players; no old usernames | Community / stats sites | Separate dataset; the salt and the hash-to-ID mapping stay in the restricted level |
| **Restricted** | Identified rows for a named list of players | Tournament organisers (their entrants), a player (themselves) | Manual export by the team, one request at a time, logged; recipient deletes the file after the event |
| **Internal** | The whole warehouse, raw files, SCD type 2 username history, logs | Project team; lecturers (read-only) | Private bucket and dataset, least-privilege service account, secrets only in `.env` / GitHub Secrets |

