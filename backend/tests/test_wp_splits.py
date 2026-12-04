"""The win-probability splits: the derived table, the window, and the ranking.

Hand-built plays prove what the fixture's one game a season cannot contain: a
scramble, a kneel, a spike, an aborted snap, a play with no win probability. Rows
written straight into the derived table prove the cohort arithmetic, because the
fixture has no quarterback with a qualifying season and no playoff plays at all.
"""

from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient

from app import main
from app.etl import derived, pbp_derive
from app.repo import players as players_repo
from app.repo import wp_splits

#: The fixture quarterback who actually throws: players 0 and 3 never hold the
#: passer id in `factories.write_pbp`, player 5 does on every sixth snap.
QB = "00-0000005"
FIXTURE_SEASONS = (2001, 2024)


def _plays_table(cur, name: str, select_sql: str) -> str:
    cur.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM pbp LIMIT 0")
    cur.execute(f"INSERT INTO {name} BY NAME {select_sql}")
    return name


# --- pure arithmetic ------------------------------------------------------------


def test_passer_rating_is_the_nfl_formula():
    # Rodgers 2011, the published line: 343/502, 4,643 yards, 45 TD, 6 INT -> 122.5.
    assert round(wp_splits.passer_rating(502, 343, 4643, 45, 6), 1) == 122.5
    # Every component capped: the perfect game.
    assert wp_splits.passer_rating(10, 10, 200, 4, 0) == pytest.approx(158.3, abs=0.05)
    assert wp_splits.passer_rating(0, 0, 0, 0, 0) is None


def test_td_int_without_an_interception_ranks_above_any_ratio_and_0_0_is_unranked():
    assert wp_splits.td_int_rank_value(25, 2) == 12.5
    assert math.isinf(wp_splits.td_int_rank_value(3, 0))
    assert wp_splits.td_int_rank_value(0, 0) is None


def test_the_window_is_a_range_of_five_point_buckets():
    assert wp_splits._window_sql(0, 100) == "TRUE"
    assert wp_splits._window_sql(10, 90) == "(wp_bucket BETWEEN 2 AND 17)"
    assert wp_splits._window_sql(20, 80) == "(wp_bucket BETWEEN 4 AND 15)"


def test_the_scale_has_no_number_where_it_lands_among_no_interception_rows():
    values = [float(v) for v in range(1, 9)] + [math.inf] * 4
    scale = wp_splits._scale(values)
    assert scale["p10"] is not None and scale["median"] is not None
    assert scale["p90"] is None
    assert wp_splits._scale([1.0, 2.0])["median"] is None  # too few to say


# --- the derived table -------------------------------------------------------------


def test_the_qb_table_counts_his_dropbacks_and_runs_and_nothing_else(built_loader):
    built_loader.ensure("pbp")
    cur = built_loader.cursor()
    pbp_derive.ensure_tables(cur)
    plays = _plays_table(
        cur,
        "wp_plays",
        """
        SELECT * FROM (VALUES
          -- play, type,      pass, rush, passer, rusher, sack, cmp, yds, td, int, wp,   qb_epa, 2pt, desc
          (1, 'pass',     1, 0, 'Q', NULL, 0, 1, 12, 0, 0, 0.52, 0.8, 0, 'pass'),
          (2, 'pass',     1, 0, 'Q', NULL, 0, 0, 0,  0, 1, 0.52, -2.0, 0, 'pass'),
          (3, 'pass',     1, 0, 'Q', NULL, 1, 0, -7, 0, 0, 0.03, -1.5, 0, 'sacked'),
          (4, 'run',      1, 0, NULL, 'Q', 0, 0, 9,  0, 0, 0.52, 0.6, 0, 'scramble'),
          (5, 'run',      0, 1, NULL, 'Q', 0, 0, 3,  0, 0, 0.97, 0.2, 0, 'designed run'),
          (6, 'qb_kneel', 0, 0, NULL, 'Q', 0, 0, -1, 0, 0, 0.99, -0.1, 0, 'kneel'),
          (7, 'qb_spike', 0, 0, 'Q', NULL, 0, 0, 0,  0, 0, 0.40, -0.3, 0, 'spike'),
          (8, 'run',      0, 1, NULL, 'Q', 0, 0, 0,  0, 0, 0.40, -4.0, 0, 'Q FUMBLES (Aborted) at X'),
          (9, 'pass',     1, 0, 'Q', NULL, 0, 1, 5,  1, 0, 0.60, 0.9, 1, 'two-point'),
          (10, 'pass',    1, 0, 'Q', NULL, 0, 1, 30, 1, 0, NULL, 1.5, 0, 'no wp'),
          (11, 'run',     0, 1, NULL, 'R', 0, 0, 4,  0, 0, 0.52, 0.1, 0, 'running back')
        ) AS t(play_id, play_type, "pass", rush, passer_player_id, rusher_player_id, sack,
               complete_pass, yards_gained, pass_touchdown, interception, wp, qb_epa,
               two_point_attempt, "desc")
        """,
    )
    cur.execute(f"UPDATE {plays} SET season = 2024, week = 1, game_id = 'G', season_type = 'REG', posteam = 'KC'")
    pbp_derive.insert_season(cur, plays, 2024, tables=[pbp_derive.table("derived_qb_game_wp")])
    rows = {
        r[0]: r[1:]
        for r in cur.execute(
            """SELECT wp_bucket, plays, attempts, completions, passing_yards, pass_touchdowns,
                      interceptions, sacks, round(epa_total, 2)
               FROM derived_qb_game_wp WHERE game_id = 'G' AND gsis_id = 'Q'"""
        ).fetchall()
    }
    # The running back never passed, so he has no rows at all.
    assert cur.execute("SELECT count(*) FROM derived_qb_game_wp WHERE gsis_id = 'R'").fetchone()[0] == 0
    # 50-55%: two passes and a scramble are plays; the passes are attempts.
    assert rows[10] == (3, 2, 1, 12.0, 0, 1, 0, -0.6)
    # 0-5%: the sack is a play, not an attempt.
    assert rows[0] == (1, 0, 0, 0.0, 0, 0, 1, -1.5)
    # 95-100%: the designed run counts, the kneel does not.
    assert rows[19] == (1, 0, 0, 0.0, 0, 0, 0, 0.2)
    # 40-45%: the spike is an attempt (as the league counts it) but not a play;
    # the aborted snap is neither.
    assert rows[8] == (0, 1, 0, 0.0, 0, 0, 0, None)
    # No win probability: kept, in no bucket. The two-point try is nowhere.
    assert rows[None] == (1, 1, 1, 30.0, 1, 0, 0, 1.5)
    assert sum(r[0] for r in rows.values()) == 6


def test_fixture_seasons_fill_the_qb_table_with_the_passing_line(built_loader):
    built_loader.ensure("pbp")
    pbp_derive.derive_all(built_loader, FIXTURE_SEASONS)
    cur = built_loader.cursor()
    for season in FIXTURE_SEASONS:
        relation = built_loader.pbp_relation(season)
        expected = cur.execute(
            f"""SELECT count(*) FROM {relation} WHERE season = {season}
                AND passer_player_id IS NOT NULL AND sack = 0 AND play_type IN ('pass','qb_spike')"""
        ).fetchone()[0]
        got = cur.execute(
            "SELECT sum(attempts) FROM derived_qb_game_wp WHERE season = ?", [season]
        ).fetchone()[0]
        assert got == expected > 0


# --- the endpoint over the fixture ---------------------------------------------


def test_all_plays_is_the_whole_line_and_a_window_is_a_part_of_it(built_loader):
    full = wp_splits.player_wp_splits(QB, loader=built_loader)
    part = wp_splits.player_wp_splits(QB, lo=10, hi=90, loader=built_loader)
    assert [r["season"] for r in full["rows"]] == list(FIXTURE_SEASONS)
    for f, p in zip(full["rows"], part["rows"]):
        assert f["plays"] == f["plays_all"]
        assert p["plays"] < f["plays"]  # the fixture puts six plays a game outside 5-95%
        assert p["plays_all"] == f["plays_all"]
    assert full["filtered"] is False and part["filtered"] is True
    assert full["total"]["plays"] == sum(r["plays"] for r in full["rows"])


def test_without_qbr_on_file_the_column_is_null_not_zero(built_loader):
    payload = wp_splits.player_wp_splits(QB, loader=built_loader)
    assert all(r["qbr"] is None for r in payload["rows"])
    qbr_scale = next(s for s in payload["cohort"]["scale"] if s["metric"] == "qbr")
    assert qbr_scale["n"] == 0 and qbr_scale["median"] is None


def test_the_hub_offers_the_tab_to_quarterbacks_only(built_loader):
    assert players_repo.player_hub(QB, loader=built_loader)["available_tabs"]["win_probability"] is True
    rb = "00-0000001"
    assert players_repo.player_hub(rb, loader=built_loader)["available_tabs"]["win_probability"] is False


def test_the_route_validates_its_window(built_loader):
    client = TestClient(main.app)
    assert client.get(f"/api/players/{QB}/win-probability?lo=10&hi=90").status_code == 200
    assert client.get(f"/api/players/{QB}/win-probability?lo=90&hi=10").status_code == 422
    assert client.get(f"/api/players/{QB}/win-probability?lo=12&hi=90").status_code == 422
    assert client.get(f"/api/players/{QB}/win-probability?games=bogus").status_code == 422
    assert client.get("/api/players/00-9999999/win-probability").status_code == 404


# --- the cohort --------------------------------------------------------------------


@pytest.fixture
def league(built_loader):
    """Twelve qualifying 2024 seasons written straight into the table, plus the
    fixture quarterback's own, so the ranking has peers to rank against."""
    # The schedule before the table: the table depends on it, and loading it
    # afterwards would rebuild the table over the rows written below.
    built_loader.ensure("games")
    derived.ensure(built_loader, pbp_derive.DERIVED_NAME, table=wp_splits.TABLE)
    cur = built_loader.cursor()
    # His one fixture game would blur the arithmetic below; this cohort is his.
    cur.execute(f"DELETE FROM {wp_splits.TABLE} WHERE gsis_id = ?", [QB])
    # 2024's fixture teams have played three games: the bar is 14 x 3 = 42 attempts.
    for i in range(12):
        for bucket, plays, epa in ((10, 140, 0.01 * i * 140), (1, 30, -0.5 * 30)):
            cur.execute(
                f"""INSERT INTO {wp_splits.TABLE} BY NAME SELECT
                    'P{i}' AS game_id, 2024 AS season, 'REG' AS season_type, 1 AS week,
                    'T-{i:02d}' AS gsis_id, 'KC' AS team, {bucket} AS wp_bucket,
                    {plays} AS plays, {epa} AS epa_total, {plays - 10} AS attempts,
                    {(plays - 10) // 2} AS completions, {(plays - 10) * 6.0} AS passing_yards,
                    {i} AS pass_touchdowns, {1 if i % 3 else 0} AS interceptions, 2 AS sacks"""
            )
    # The subject: a 0.065 EPA a play at 50-55%, and a blowout's worth of
    # garbage-time production at 0-5% that a window should take away.
    for bucket, plays, epa in ((10, 140, 0.065 * 140), (0, 60, 0.6 * 60)):
        cur.execute(
            f"""INSERT INTO {wp_splits.TABLE} BY NAME SELECT
                'S' AS game_id, 2024 AS season, 'REG' AS season_type, 1 AS week,
                '{QB}' AS gsis_id, 'KC' AS team, {bucket} AS wp_bucket,
                {plays} AS plays, {epa} AS epa_total, {plays - 10} AS attempts,
                {(plays - 10) // 2} AS completions, {(plays - 10) * 6.0} AS passing_yards,
                3 AS pass_touchdowns, 1 AS interceptions, 2 AS sacks"""
        )
    return built_loader


def test_a_number_is_ranked_against_peers_measured_in_the_same_window(league):
    payload = wp_splits.player_wp_splits(QB, lo=10, hi=90, loader=league)
    row = next(r for r in payload["rows"] if r["season"] == 2024)
    # In the window he is 0.065 a play: better than T-00..T-06 (0.00-0.06), worse
    # than T-07..T-11. Seven of the twelve others, out of a cohort of thirteen.
    assert row["epa_per_play"] == pytest.approx(0.065)
    assert row["percentiles"]["epa_per_play"] == pytest.approx(round(100 * 7 / 12, 1))
    assert row["in_cohort"] is True and row["low_sample"] is False
    assert payload["cohort"]["size"] == 13
    assert "win probability" in payload["cohort"]["qualification"]


def test_garbage_time_moves_the_rank_when_the_window_is_opened(league):
    full = next(r for r in wp_splits.player_wp_splits(QB, loader=league)["rows"] if r["season"] == 2024)
    part = next(r for r in wp_splits.player_wp_splits(QB, lo=10, hi=90, loader=league)["rows"] if r["season"] == 2024)
    assert full["epa_per_play"] > part["epa_per_play"]
    assert full["percentiles"]["epa_per_play"] > part["percentiles"]["epa_per_play"]


def test_the_scale_reads_off_the_cohort(league):
    payload = wp_splits.player_wp_splits(QB, lo=10, hi=90, loader=league)
    epa = next(s for s in payload["cohort"]["scale"] if s["metric"] == "epa_per_play")
    assert epa["n"] == 13
    assert epa["p10"] < epa["median"] < epa["p90"]
    assert epa["first_season"] == epa["last_season"] == 2024


def test_the_final_playoff_game_is_his_latest_and_carries_its_result(built_loader):
    built_loader.ensure("games")
    derived.ensure(built_loader, pbp_derive.DERIVED_NAME, table=wp_splits.TABLE)
    cur = built_loader.cursor()
    # The fixture's 2024 Super Bowl is BUF at KC, 20-27. Put him in it, and in a
    # Divisional game a week earlier that the schedule does not hold.
    sb = cur.execute(
        "SELECT game_id, home_team FROM games WHERE season = 2024 AND game_type = 'SB'"
    ).fetchone()
    for game_id, week in (("2024_18_X_Y", 18), (sb[0], 19)):
        cur.execute(
            f"""INSERT INTO {wp_splits.TABLE} BY NAME SELECT
                '{game_id}' AS game_id, 2024 AS season, 'POST' AS season_type, {week} AS week,
                '{QB}' AS gsis_id, '{sb[1]}' AS team, 10 AS wp_bucket,
                40 AS plays, 4.0 AS epa_total, 30 AS attempts, 20 AS completions,
                250.0 AS passing_yards, 2 AS pass_touchdowns, 0 AS interceptions, 1 AS sacks"""
        )
    # ESPN's game file, keyed on its own player id and on the playoff round
    # (game_week 4 is the Super Bowl). The fixture models no QBR file, so it is
    # written here, as nflverse publishes it: the id is text.
    cur.execute(
        """CREATE TABLE qbr_week AS SELECT * FROM (VALUES
             (2024, 'Playoffs', 4, 'Super Bowl', '3005', 'Player 5', 'KC', 'BUF', 71.2, 44.0),
             (2024, 'Playoffs', 2, 'Divisional', '3005', 'Player 5', 'KC', 'X', 12.0, 41.0)
           ) AS t(season, season_type, game_week, week_text, player_id, name_display,
                  team_abb, opp_abb, qbr_total, qb_plays)"""
    )
    payload = wp_splits.player_wp_splits(QB, games="final", loader=built_loader)
    (row,) = [r for r in payload["rows"] if r["season"] == 2024]
    assert row["qbr"] == 71.2  # the Super Bowl's, not the Divisional game's
    assert row["game"]["game_id"] == sb[0]
    assert row["game"]["round"] == "Super Bowl"
    assert row["game"]["result"] == "W" and row["game"]["team_score"] == 27
    assert row["td_int"] is None and row["touchdowns"] == 2  # no INT: no ratio printed
