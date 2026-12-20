-- =====================================================================
-- Aggregate tables published to the dashboard (Google Sheets -> Looker
-- Studio). Run by src/publish/sheets.py after the warehouse load.
--
-- Rules (docs/privacy.md, docs/consumers.md - "Public" level):
--   * aggregates only: no player_id, no username, ever;
--   * groups with fewer than __MIN_GROUP__ players are not published.
--
-- Each block starts with "-- name: <tab>"; the name becomes the sheet tab.
-- __MIN_GROUP__ is replaced by an integer from settings before running.
-- =====================================================================

-- name: daily_summary
-- One row per snapshot: size of the leaderboard and its TR distribution.
-- active_players = players whose games_played increased since their previous
-- API snapshot; new_players = first appearance in the API snapshots.
-- Both are NULL on the 2023 baseline and on the first API day.
WITH s AS (
    SELECT
        p.player_id, d.full_date, f.source, f.tr, f.is_decaying, f.games_played,
        lag(f.games_played) OVER w AS prev_games,
        lag(d.full_date)    OVER w AS prev_date
    FROM fact_player_snapshot AS f
    JOIN dim_player AS p USING (player_key)
    JOIN dim_date   AS d USING (date_key)
    WINDOW w AS (PARTITION BY p.player_id, f.source ORDER BY d.full_date)
),
first_api AS (
    SELECT min(full_date) AS first_day FROM s WHERE source = 'tetrio_api'
)
SELECT
    full_date                                   AS snapshot_date,
    source,
    count(*)                                    AS players,
    round(avg(tr), 1)                           AS avg_tr,
    round(median(tr), 1)                        AS median_tr,
    round(quantile_cont(tr, 0.99), 1)           AS p99_tr,
    round(avg(CAST(is_decaying AS DOUBLE)), 4)  AS decaying_share,
    CASE WHEN source = 'tetrio_api' AND full_date > (SELECT first_day FROM first_api)
         THEN count(*) FILTER (WHERE games_played > prev_games) END AS active_players,
    CASE WHEN source = 'tetrio_api' AND full_date > (SELECT first_day FROM first_api)
         THEN count(*) FILTER (WHERE prev_date IS NULL) END        AS new_players
FROM s
GROUP BY full_date, source
ORDER BY snapshot_date;

-- name: rank_distribution
-- Players per rank on every snapshot; share = fraction of that snapshot.
SELECT * FROM (
    SELECT
        d.full_date   AS snapshot_date,
        f.source,
        r.rank_code,
        r.rank_group,
        r.rank_order,
        count(*)      AS players,
        round(count(*) / sum(count(*)) OVER (PARTITION BY d.full_date), 4) AS share
    FROM fact_player_snapshot AS f
    JOIN dim_date      AS d USING (date_key)
    JOIN dim_rank_tier AS r ON r.rank_key = f.rank_key
    GROUP BY d.full_date, f.source, r.rank_code, r.rank_group, r.rank_order
)
WHERE players >= __MIN_GROUP__
ORDER BY snapshot_date, rank_order;

-- name: tr_thresholds
-- TR range of each rank on every snapshot: how the rank boundaries move.
SELECT
    d.full_date                         AS snapshot_date,
    f.source,
    r.rank_code,
    r.rank_order,
    count(*)                            AS players,
    round(min(f.tr), 1)                 AS min_tr,
    round(median(f.tr), 1)              AS median_tr,
    round(max(f.tr), 1)                 AS max_tr
FROM fact_player_snapshot AS f
JOIN dim_date      AS d USING (date_key)
JOIN dim_rank_tier AS r ON r.rank_key = f.rank_key
WHERE f.tr IS NOT NULL
GROUP BY d.full_date, f.source, r.rank_code, r.rank_order
HAVING count(*) >= __MIN_GROUP__
ORDER BY snapshot_date, r.rank_order;

-- name: playstyle_by_rank
-- Average playstyle per rank on every snapshot.
-- attack_per_piece = APM / (PPS * 60); vs_per_apm = VS / APM.
SELECT
    d.full_date                                              AS snapshot_date,
    f.source,
    r.rank_code,
    r.rank_order,
    count(*)                                                 AS players,
    round(avg(f.apm), 2)                                     AS avg_apm,
    round(avg(f.pps), 3)                                     AS avg_pps,
    round(avg(f.vs), 2)                                      AS avg_vs,
    round(avg(f.apm / (f.pps * 60)) FILTER (WHERE f.pps > 0), 4) AS avg_attack_per_piece,
    round(avg(f.vs / f.apm)        FILTER (WHERE f.apm > 0), 4) AS avg_vs_per_apm
FROM fact_player_snapshot AS f
JOIN dim_date      AS d USING (date_key)
JOIN dim_rank_tier AS r ON r.rank_key = f.rank_key
GROUP BY d.full_date, f.source, r.rank_code, r.rank_order
HAVING count(*) >= __MIN_GROUP__
ORDER BY snapshot_date, r.rank_order;

-- name: rank_transitions
-- Players ranked in September 2023 AND in the latest snapshot:
-- how many moved from each 2023 rank to each current rank.
WITH latest_day AS (
    SELECT max(d.full_date) AS day
    FROM fact_player_snapshot AS f JOIN dim_date AS d USING (date_key)
    WHERE f.source = 'tetrio_api'
),
base AS (
    SELECT p.player_id, r.rank_code, r.rank_order
    FROM fact_player_snapshot AS f
    JOIN dim_player    AS p USING (player_key)
    JOIN dim_rank_tier AS r ON r.rank_key = f.rank_key
    WHERE f.source = 'kaggle_2023'
),
latest AS (
    SELECT p.player_id, r.rank_code, r.rank_order
    FROM fact_player_snapshot AS f
    JOIN dim_player    AS p USING (player_key)
    JOIN dim_date      AS d USING (date_key)
    JOIN dim_rank_tier AS r ON r.rank_key = f.rank_key
    WHERE f.source = 'tetrio_api' AND d.full_date = (SELECT day FROM latest_day)
)
SELECT
    b.rank_code                    AS rank_2023,
    b.rank_order                   AS rank_order_2023,
    l.rank_code                    AS rank_now,
    l.rank_order                   AS rank_order_now,
    l.rank_order - b.rank_order    AS rank_steps,
    count(*)                       AS players
FROM base AS b
JOIN latest AS l USING (player_id)
GROUP BY b.rank_code, b.rank_order, l.rank_code, l.rank_order
HAVING count(*) >= __MIN_GROUP__
ORDER BY rank_order_2023, rank_order_now;

-- name: progression_by_rank
-- For each 2023 rank: how many of those players are still on the
-- leaderboard and how their TR changed (median), plus share that climbed.
WITH latest_day AS (
    SELECT max(d.full_date) AS day
    FROM fact_player_snapshot AS f JOIN dim_date AS d USING (date_key)
    WHERE f.source = 'tetrio_api'
),
base AS (
    SELECT p.player_id, r.rank_code, r.rank_order, f.tr
    FROM fact_player_snapshot AS f
    JOIN dim_player    AS p USING (player_key)
    JOIN dim_rank_tier AS r ON r.rank_key = f.rank_key
    WHERE f.source = 'kaggle_2023'
),
latest AS (
    SELECT p.player_id, r.rank_order, f.tr
    FROM fact_player_snapshot AS f
    JOIN dim_player    AS p USING (player_key)
    JOIN dim_date      AS d USING (date_key)
    JOIN dim_rank_tier AS r ON r.rank_key = f.rank_key
    WHERE f.source = 'tetrio_api' AND d.full_date = (SELECT day FROM latest_day)
)
SELECT
    b.rank_code                                        AS rank_2023,
    b.rank_order                                       AS rank_order_2023,
    count(*)                                           AS players_2023,
    count(l.player_id)                                 AS still_ranked,
    round(count(l.player_id) / count(*), 4)            AS retention,
    round(median(b.tr) FILTER (WHERE l.player_id IS NOT NULL), 1) AS median_tr_2023,
    round(median(l.tr), 1)                             AS median_tr_now,
    round(median(l.tr - b.tr), 1)                      AS median_tr_change,
    round(avg(CAST(l.rank_order > b.rank_order AS DOUBLE))
          FILTER (WHERE l.player_id IS NOT NULL), 4)   AS share_climbed
FROM base AS b
LEFT JOIN latest AS l USING (player_id)
GROUP BY b.rank_code, b.rank_order
HAVING count(l.player_id) >= __MIN_GROUP__
ORDER BY rank_order_2023;

-- name: country_summary
-- Latest snapshot per country (country as valid on that date, SCD type 2).
SELECT
    coalesce(p.country, 'Unknown')                        AS country,
    count(*)                                              AS players,
    round(avg(f.tr), 1)                                   AS avg_tr,
    round(median(f.tr), 1)                                AS median_tr,
    round(avg(f.apm), 2)                                  AS avg_apm,
    round(avg(f.pps), 3)                                  AS avg_pps,
    round(avg(CAST(r.rank_order >= 15 AS DOUBLE)), 4)     AS share_ss_or_above
FROM fact_player_snapshot AS f
JOIN dim_player    AS p USING (player_key)
JOIN dim_date      AS d USING (date_key)
LEFT JOIN dim_rank_tier AS r ON r.rank_key = f.rank_key
WHERE f.source = 'tetrio_api'
  AND d.full_date = (SELECT max(d2.full_date)
                     FROM fact_player_snapshot AS f2 JOIN dim_date AS d2 USING (date_key)
                     WHERE f2.source = 'tetrio_api')
GROUP BY coalesce(p.country, 'Unknown')
HAVING count(*) >= __MIN_GROUP__
ORDER BY players DESC;
