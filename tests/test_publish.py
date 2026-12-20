"""Tests for the dashboard publish step (no Google access needed)."""
import duckdb
import pandas as pd
import pytest

from src.load.warehouse import build
from src.publish.sheets import build_aggregates, load_queries, to_values

MIN_GROUP = 10


def _warehouse(tmp_path):
    """In-memory warehouse: 12 players in rank 'a' (ES), 3 players in 'x' (JP).

    2023: all 15 players ranked one step lower. Two API days: on the second
    day 5 of the 'a' players played games (games_played goes up).
    """
    rows = []
    for i in range(15):
        big = i < 12
        pid, country = f"p{i}", ("ES" if big else "JP")
        rank_now, rank_2023 = ("a", "a-") if big else ("x", "u")
        tr = 15000.0 + i * 10 if big else 24000.0 + i
        rows.append((pid, "2023-09-01", "kaggle_2023", f"user{i}", country,
                     rank_2023, tr - 1000, 100))
        rows.append((pid, "2026-11-22", "tetrio_api", f"user{i}", country,
                     rank_now, tr, 200))
        played = 200 + (5 if i < 5 else 0)
        rows.append((pid, "2026-11-23", "tetrio_api", f"user{i}", country,
                     rank_now, tr + 5, played))
    df = pd.DataFrame(rows, columns=["player_id", "snapshot_date", "source", "username",
                                     "country", "rank", "tr", "gamesplayed"])
    df["snapshot_date"] = pd.to_datetime(df["snapshot_date"])
    df["bestrank"] = df["rank"]
    df["glicko"], df["rd"], df["gxe"] = 1500.0, 60.0, 50.0
    df["apm"], df["pps"], df["vs"] = 60.0, 2.0, 120.0
    df["gameswon"] = df["gamesplayed"] // 2
    df["decaying"] = False
    path = tmp_path / "player_snapshots.parquet"
    df.to_parquet(path, index=False)

    con = duckdb.connect()
    build(con, path)
    return con


@pytest.fixture
def tables(tmp_path):
    con = _warehouse(tmp_path)
    yield build_aggregates(con, min_group=MIN_GROUP)
    con.close()


def test_every_query_has_a_table(tables):
    assert set(tables) == set(load_queries())


def test_no_individual_data_is_published(tables):
    for name, df in tables.items():
        assert not {"player_id", "player_key", "username"} & set(df.columns), name


def test_small_groups_are_hidden(tables):
    latest = tables["rank_distribution"]
    latest = latest[latest["snapshot_date"] == latest["snapshot_date"].max()]
    assert list(latest["rank_code"]) == ["a"]          # 'x' has only 3 players
    assert list(tables["country_summary"]["country"]) == ["ES"]   # JP has 3


def test_share_uses_all_players_even_if_a_group_is_hidden(tables):
    latest = tables["rank_distribution"]
    latest = latest[latest["snapshot_date"] == latest["snapshot_date"].max()]
    assert latest["share"].iloc[0] == pytest.approx(12 / 15, abs=1e-4)


def test_daily_summary_activity(tables):
    s = tables["daily_summary"].set_index("snapshot_date")
    day1, day2 = pd.Timestamp("2026-11-22"), pd.Timestamp("2026-11-23")
    assert s.loc[day2, "players"] == 15
    assert s.loc[day2, "active_players"] == 5          # played between the two days
    assert s.loc[day2, "new_players"] == 0
    assert pd.isna(s.loc[day1, "active_players"])      # first API day: unknown


def test_progression_and_transitions(tables):
    prog = tables["progression_by_rank"].set_index("rank_2023")
    assert prog.loc["a-", "still_ranked"] == 12
    assert prog.loc["a-", "share_climbed"] == pytest.approx(1.0)
    assert prog.loc["a-", "median_tr_change"] == pytest.approx(1005.0)
    trans = tables["rank_transitions"]
    assert list(zip(trans["rank_2023"], trans["rank_now"])) == [("a-", "a")]


def test_to_values_produces_plain_cells():
    df = pd.DataFrame({"d": pd.to_datetime(["2026-11-22"]), "n": [pd.NA],
                       "x": [1.5], "k": pd.array([3], dtype="Int64")})
    assert to_values(df) == [["d", "n", "x", "k"], ["2026-11-22", "", 1.5, 3]]


class _FakeWorksheet:
    def __init__(self, title, rows=0, cols=0):
        self.title, self.size, self.values = title, (rows, cols), []

    def resize(self, rows, cols):
        self.size = (rows, cols)

    def update(self, values, range_name, value_input_option):
        self.values = values

    def get_all_values(self):
        return self.values


class _FakeSpreadsheet:
    def __init__(self):
        self.tabs = {"Sheet1": _FakeWorksheet("Sheet1"),
                     "tr_thresholds": _FakeWorksheet("tr_thresholds")}
        self.tabs["tr_thresholds"].values = [["old"]] * 50     # longer old table

    def worksheets(self):
        return list(self.tabs.values())

    def add_worksheet(self, title, rows, cols):
        self.tabs[title] = _FakeWorksheet(title, rows, cols)
        return self.tabs[title]

    def del_worksheet(self, ws):
        del self.tabs[ws.title]


def test_publish_to_sheets_replaces_tabs(tables, monkeypatch, tmp_path):
    import sys
    import types

    from src.publish.sheets import publish_to_sheets

    book = _FakeSpreadsheet()
    client = types.SimpleNamespace(open_by_key=lambda key: book)
    monkeypatch.setitem(sys.modules, "gspread", types.SimpleNamespace(
        service_account_from_dict=lambda info: client))

    publish_to_sheets(tables, "sheet-id", {"type": "service_account"})

    assert set(book.tabs) == set(tables)                  # empty Sheet1 removed
    ws = book.tabs["tr_thresholds"]
    assert ws.values[0] == list(tables["tr_thresholds"].columns)
    assert ws.size == (len(tables["tr_thresholds"]) + 1, tables["tr_thresholds"].shape[1])


def test_key_errors_never_echo_the_secret():
    from src.publish.sheets import _service_account_info

    secret = '{"type": "service_account", "private_key": "TOP-SECRET" '   # broken JSON
    with pytest.raises(ValueError) as err:
        _service_account_info(secret)
    assert "TOP-SECRET" not in str(err.value)
    with pytest.raises(ValueError):
        _service_account_info("")
    info = _service_account_info('{"type": "service_account", "client_email": "a@b"}')
    assert info["client_email"] == "a@b"
