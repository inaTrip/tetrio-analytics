# Privacy Reflection

Which privacy concerns our data and pipeline raise, what we already do about them, and what we would still need to do before this project could be used outside the classroom.

This is a reflection for a student project, not legal advice. References to the GDPR (General Data Protection Regulation, EU 2016/679) are given so that each concern is tied to a concrete rule.

## 1. What personal data we hold

| Field | Source | Personal data? | Why |
|---|---|---|---|
| `player_id` (`_id` / `id`) | D1, D2 | **Yes** | A persistent online identifier: it singles out one person's account forever (GDPR Art. 4(1) lists "online identifiers") |
| `username` | D1, D2 | **Yes** | Chosen by the person, often reused on other platforms (Twitch, Discord, YouTube), so it can be linked to a real identity |
| `country` | D1, D2 | **Yes**, combined with the above | Narrows down who the person is |
| League statistics (TR, rank, APM, PPS, games played…) | D1, D2 | **Yes**, because they are linked to the ID | Describe a person's activity and performance |
| `verified`, 40-line sprint and blitz records | D2 only | Yes | Same reason |

**Volume:** about 36,000 players per daily snapshot, one snapshot every day since 22/11/2026, plus 45,197 players from September 2023: more than 75,000 different people in total.

**"It is public" does not make it non-personal.** Every field above is visible on TETR.IO's website and API, but the GDPR still applies to personal data that is publicly available. Public availability changes *how* we may use it, not *whether* the rules apply.

## 2. Concrete concerns

### 2.1 We create information that did not exist: activity profiles over time

This is the most important concern, and it comes directly from the purpose of the project. TETR.IO shows only the **current** state of each player. Our pipeline stores a snapshot **every day**, so for each player we can now see:

- **When they play:** a daily change in `games played` shows on which days a person played and roughly how much.
- **When they stopped:** a player disappearing from the leaderboard, or the `decaying` flag, reveals inactivity.
- **How their skill evolves:** TR and rank over weeks.

No single snapshot reveals this; the **accumulation** does. A daily history of when an identifiable person is active is a behavioural profile, even if each data point was public.

### 2.2 We keep usernames that people chose to change

Our player dimension is a **slowly changing dimension of type 2**: when a username or country changes, we keep the old version. On real data, **687 players** had changed their username or country between 2023 and the first run. A person who renames their account may want to break the link with their old name (for example after harassment, or simply to leave an old identity behind). Our warehouse keeps that link permanently. This is a good modelling choice for analytics, and a privacy cost at the same time.

### 2.3 Re-identification through linkage

`username` + `country` + activity times can be cross-referenced with other platforms where people use the same name (streaming, social media). Our data alone does not contain real names, but it makes such linkage easier, especially for well-known top players.

### 2.4 Data inherited from a third party

The 2023 baseline (D2) was collected by another person and published on Kaggle under a public-domain licence. **A licence covers copyright, not data protection:** it allows us to reuse the file, but it does not tell us whether the players were informed or whether the original collection was lawful. We inherit that uncertainty.

### 2.5 Possible minors

The game's audience may include people under 18. We cannot know anyone's age from the data, so we cannot exclude minors. This is a reason to apply stronger protection to all records rather than trying to identify minors (which would require collecting even more data).

### 2.6 Publishing results with usernames

Some of our outputs name individuals: for example the query "top 10 TR improvements between 2023 and today" lists usernames, and a public dashboard with per-player charts would expose individual histories to anyone. Showing named individuals is not needed to communicate our insights, which are about rank tiers and the population as a whole.

### 2.7 Where the data is stored

The raw files, the curated layer and the warehouse are stored on one team member's laptop. A lost or stolen laptop would expose all collected history. The planned cloud migration moves the risk to access control (who can read the bucket and the warehouse) and to accidental public sharing.

## 3. What we already do

| Measure | Where | Principle |
|---|---|---|
| **Data minimisation at ingestion:** only ID, username, country and league statistics are kept. Biography and linked social accounts (Twitch, Twitter, Discord IDs), which the API returns in profiles, are discarded before anything is written to disk | `src/ingestion/tetrio_api.py` (`KEEP_FIELDS`) | GDPR Art. 5(1)(c), data minimisation |
| **No data in the code repository:** raw, curated and warehouse files are excluded by `.gitignore`; only code and documentation are published | `.gitignore` | Confidentiality |
| **Secrets outside the code:** API token and alert webhook only in `.env`, never committed or logged | `.env`, `src/monitoring/alerts.py` | Security |
| **Deletion is possible in one step:** removing a player from the raw files and re-running the pipeline removes them from every downstream table, because curated and warehouse layers are rebuilt from raw on every run | `docs/architecture.md`, Section 1.2 | GDPR Art. 17, right to erasure |
| **Retention policy defined:** raw files compressed and moved to cold storage after 90 days; logs kept 30 days | `docs/architecture.md`, Section 1.2 | GDPR Art. 5(1)(e), storage limitation |

## 4. What we would still need to do

| # | Measure | Addresses | Effort |
|---|---|---|---|
| 1 | **Show only aggregates in public outputs** (dashboard, presentation): rank tiers, distributions, averages. Where an individual example is needed, replace the username with a label such as "Player A" | 2.3, 2.6 | Low: a rule for the dashboard and the slides |
| 2 | **Pseudonymise the analytics layer:** replace `player_id` and `username` with a salted hash in the tables used by the dashboard, keeping the mapping in a separate, restricted table | 2.1, 2.3 | Medium |
| 3 | **Do not expose previous usernames:** keep SCD type 2 history for internal analysis, but never show old names in any output | 2.2 | Low |
| 4 | **Delete the data when it is no longer needed:** for this academic project, delete raw files, curated layer and warehouse once the course has been assessed | 2.1, 2.7 | Low |
| 5 | **Implement the deletion procedure as a script** (remove one `player_id` from every raw file, then re-run) and the retention policy (compression and deletion of old files), which are defined but not automated | 2.1, 2.2 | Medium |
| 6 | **Protect stored data:** encrypted disk on the laptop now; private bucket, least-privilege service account and no public sharing after the cloud migration | 2.7 | Low / medium |
| 7 | **Transparency:** a short public notice (e.g. in the README) explaining what is collected, why, for how long, and how to ask for deletion. GDPR Art. 14 requires informing people when data is not collected from them directly; Art. 14(5)(b) allows exceptions for research when informing each person individually is impossible, provided the information is made public | 2.1, 2.4 | Low |

**Legal basis (to be confirmed by someone qualified):** for a non-commercial academic project, the most plausible basis is legitimate interest (GDPR Art. 6(1)(f)), together with the safeguards for research in Art. 89 (minimisation, pseudonymisation). Using the data for any other purpose (for example selling insights about named players) would need a new assessment.

## 5. Summary

| Concern | Risk | Status |
|---|---|---|
| Daily activity profiles created by our pipeline | **High** (it is the core of the product) | Partly mitigated (minimisation); aggregation and pseudonymisation pending |
| History of changed usernames (SCD2) | Medium | Pending: never show old names |
| Re-identification through linkage | Medium | Pending: aggregates only in public outputs |
| Third-party 2023 data | Medium | Accepted with transparency; minimisation applied |
| Possible minors | Medium | Covered by protecting all records equally |
| Storage on one laptop | Medium | Data kept out of Git; disk encryption recommended |
| Personal fields not needed (bio, social accounts) | Low | **Done:** never stored |

**Lesson for the design:** the same decision that creates the value of this project, keeping a daily history, also creates its main privacy risk. The response is not to stop collecting, but to collect only what the analysis needs, publish only aggregates, and keep the ability to delete any person's data at any time.
