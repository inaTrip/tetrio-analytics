# AI Applicability Reflection

Where machine learning could add value **inside this pipeline**, using the data we collect.

## 1. Anomaly detection on the daily snapshot (alerting)

**Problem today.** Alert A3 (`docs/monitoring.md`) compares only the total player count with the previous day, using fixed thresholds (5% / 20%). It misses failures that keep the total plausible but corrupt the content, for example:
- pagination stops early, so the lowest ranks are missing, but the count only drops by 4%;
- the API renames a rank code or changes a field's scale, so TR or APM values shift while the row count is identical;
- a sentinel value (`-1`) appears in a new column and turns thousands of values into nulls.

**Input data.** One row per day of aggregates computed from the fact table after the load: players per rank tier, TR percentiles (p1, p50, p99), mean and standard deviation of APM / PPS / VS per rank group, share of nulls per column, share of `is_decaying`, new and disappeared `player_id`s vs. the previous day.

**Approach.** To start simple for each aggregate, we calculate rolling median and median absolute deviation over the last 14–28 days and an alert when today is more than k deviations away. Later, a multivariate model  over the whole vector, to catch combinations that look normal one metric at a time.

**Expected benefit.**
- Catches silent data problems that the current checks do not see before it reaches the dashboard.
- Thresholds learned from our own history instead of guessed from the first two runs.
- Says*which metric moved, so the alert points to the cause.

**Limitations.**
- Little history: a few weeks of snapshots is barely enough for a stable baseline; the fixed thresholds must stay until then.
- Real events look like anomalies: a season reset, a change to the rating algorithm or a game update moves all distributions at once. The model cannot tell a real change from a bug, so these alerts should be warnings reviewed by a person.
- Every alert that turns out to be a real event teaches the baseline that the new level is normal; after a reset the model needs time to re-learn.

## 2. Forecasting a player's TR

**Input data.** Per-player time series from the fact table: daily `tr`, `glicko`, `rd`, change in `games_played` and `games_won` (activity and recent win rate), `apm` / `pps` / `vs` and their trend, `is_decaying`, plus the 2023 value as a long-term starting point.

**Approach.** First a simple baseline (TR stays the same; or the player's recent linear trend). Then a prediction model like a gradient-boosting regressor predicting TR in 7 or 30 days from features over a rolling window (recent TR slope, games per day, win rate, APM/PPS gap vs. the average of the player's rank). The baseline matters because the model is only useful if it beats it.

**Expected benefit.**
- Estimated time to the next rank for a player, or for a whole tier ("players at A typically reach S in N weeks"), which is the question players actually ask.
- Tournament organisers: a player whose TR is far below what their APM/PPS/VS predict may be sandbagging to enter a lower bracket.
- Developers: expected rank distribution in a month, to see whether the ladder is inflating.

**Limitations.**
- Short history: a few weeks of daily data and one point three years earlier. Nothing in between, so the 2023 to today change cannot be used as a trajectory.
- TR depends on opponents, not only on the player's own stats; we do not store match results, so a large part of the variance is unexplainable with our data.
- Inactive players: most of the leaderboard plays few games per day; their TR barely moves and decay rules dominate. The model has to be judged separately on active players.
- Privacy: an individual forecast is a profile of an identifiable person (`docs/privacy.md`). Individual predictions stay internal or go only to the player themselves; public outputs show forecasts per tier.

## 3. Clustering playstyles from APM / PPS / VS

**Input data.** Latest snapshot: `apm`, `pps`, `vs`, and derived ratios that describe style rather than level: attack per piece = APM / (PPS × 60), VS / APM (how much of a player's output is garbage clearing and downstack vs. pure attack), plus `rank`. Players with high `rd` (few games, unreliable stats) are excluded.

**Approach.** Standardise the features within each rank group, then perform a clustering method like k-means. Without this step, the clusters would simply rediscover rank, because every metric grows with skill. Repeat on the 2023 baseline (APM, PPS and VS exist there too) and compare.

**Expected benefit.**
- Named profiles inside each tier, e.g. "fast but inefficient" (high PPS, low attack per piece) vs. "slow and efficient": more useful advice for a player than "raise your APM".
- Which profiles are over-represented among players who climbed since 2023 which style progresses best.
- Whether the meta changed between 2023 and today (shift in cluster shares at the same rank).

**Limitations.**
- Three raw metrics, all strongly correlated: the feature space is small, so clusters may be weak or unstable; we must check silhouette scores and stability across days before naming them.
- Averages, not behaviour: APM/PPS/VS summarise a player's whole league history. The data that describes real playstyle (piece placement, T-spins, combos) is in replays, which we do not have; the replay dataset was discarded because it has no player ID.
- Choosing k and naming the clusters are human judgements so the result is descriptive, not proof of a causal "best style".

## 4. Flagging unusual accounts for review

**Input data.** Latest snapshot plus history: TR vs. APM / PPS / VS, `games_played`, `rd`, accounts that appear at a high rank with no earlier snapshot, and very large one-day TR jumps.

**Approach.** Unsupervised outlier detection to list accounts whose stats do not fit their rating, e.g. a new account at X rank with very few games (possible smurf/alt/cheater) or stats far above everyone else at that rank.

**Expected benefit.** A short review list for developers or tournament organisers instead of manual browsing of 36,000 players; it also catches leftover data errors that passed the quality rules.

**Limitations.**
- No ground truth: we never learn which accounts were really smurfs or cheaters (unless obvious), so precision cannot be measured.
- Many outliers are legitimate (a strong player's new account, a returning player), so the list will be noisy.

