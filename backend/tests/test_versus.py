"""Tests for `app.repo.versus` and `GET /api/compare/players`.

The fixture's weekly generator gives every player passing, rushing and receiving
columns and no defensive ones, and `passing_cpoe` only in 2024 — the charting
boundary in miniature. Two things it does not model are built here by hand: a game
two players both appeared in, and ESPN's QBR.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app import sources
from app.repo import versus

P0, P1, P2, P3 = "00-0000000", "00-0000001", "00-0000002", "00-0000003"
FORBIDDEN = re.compile(r"all[\s\-_]?time", re.IGNORECASE)


def _section(payload, section_id):
    return next((s for s in payload["sections"] if s["id"] == section_id), None)


def _row(payload, section_id, row_id):
    section = _section(payload, section_id)
    assert section is not None, f"no {section_id} section"
    return next((r for r in section["rows"] if r["id"] == row_id), None)


def _cell(row, pid):
    return next(c for c in row["values"] if c["player_id"] == pid)


def test_rates_are_computed_from_summed_counts_never_averaged(built_loader):
    payload = versus.player_versus([P0, P1], loader=built_loader)
    sums = dict(
        (pid, (c, a, y))
        for pid, c, a, y in built_loader.cursor().execute(
            """
            SELECT player_id, sum(completions), sum(attempts), sum(passing_yards)
            FROM player_season_reg WHERE player_id IN (?, ?) GROUP BY player_id
            """,
            [P0, P1],
        ).fetchall()
    )
    for pid in (P0, P1):
        completions, attempts, yards = sums[pid]
        assert _cell(_row(payload, "passing", "completion_pct"), pid)["value"] == pytest.approx(
            completions / attempts * 100, abs=1e-3
        )
        assert _cell(_row(payload, "passing", "yards_per_attempt"), pid)["value"] == pytest.approx(
            yards / attempts, abs=1e-3
        )
        attempts_cell = _cell(_row(payload, "passing", "attempts"), pid)
        games = next(p["games"] for p in payload["players"] if p["gsis_id"] == pid)
        assert attempts_cell["per_game"] == pytest.approx(attempts / games, abs=1e-3)


def test_unset_span_is_the_players_own_seasons(built_loader):
    payload = versus.player_versus([P0, P1], loader=built_loader)
    span = payload["span"]
    assert (span["first"], span["last"]) == (2001, 2024)
    assert span["available_first"] == sources.FIRST_SEASON
    assert span["games"] == "reg" and span["shared"] is False


def test_a_metric_younger_than_the_span_says_so_and_has_no_value_before_it(built_loader):
    full = versus.player_versus([P0, P1], first=2001, last=2024, loader=built_loader)
    cpoe = _row(full, "passing_efficiency", "cpoe")
    assert cpoe is not None
    assert cpoe["first_season"] == sources.CHARTING_FIRST_SEASON
    assert str(sources.CHARTING_FIRST_SEASON) in cpoe["window_note"]

    # 2001 alone predates charting: the row has nothing for anyone and is left out,
    # rather than shown as a line of zeros.
    early = versus.player_versus([P0, P1], first=2001, last=2001, loader=built_loader)
    assert _row(early, "passing_efficiency", "cpoe") is None

    late = versus.player_versus([P0, P1], first=2024, last=2024, loader=built_loader)
    assert "window_note" not in _row(late, "passing_efficiency", "cpoe")


def test_a_section_nobody_has_volume_in_is_left_out(built_loader):
    payload = versus.player_versus([P0, P1, P2], loader=built_loader)
    ids = [s["id"] for s in payload["sections"]]
    assert "passing" in ids and "receiving" in ids
    # The fixture carries no defensive columns at all.
    assert "defense" not in ids


def test_a_player_with_no_games_in_the_span_is_a_gap_not_a_zero(built_loader):
    payload = versus.player_versus([P0, P1], first=2010, last=2012, loader=built_loader)
    assert payload["sections"] == []
    assert all(p["games"] == 0 for p in payload["players"])
    assert len([n for n in payload["notes"] if "no regular-season games" in n]) == 2


@pytest.mark.parametrize(
    "ids, error",
    [([P0], versus.VersusRequestError), ([P0] * 7, versus.VersusRequestError)],
)
def test_the_sheet_needs_two_to_six_players(built_loader, ids, error):
    with pytest.raises(error):
        versus.player_versus(ids, loader=built_loader)


def test_too_many_distinct_players_is_refused(built_loader):
    with pytest.raises(versus.VersusRequestError):
        versus.player_versus([f"00-00000{i:02d}" for i in range(7)], loader=built_loader)


def test_an_unknown_player_is_named(built_loader):
    with pytest.raises(versus.UnknownPlayers) as caught:
        versus.player_versus([P0, "00-9999999"], loader=built_loader)
    assert caught.value.ids == ["00-9999999"]


def _add_meeting(loader) -> None:
    """P3 on BUF in the 2024 week 1 game that P2 played for KC (KC won 18-10)."""
    loader.ensure("player_week")
    loader.ensure("games")
    loader.cursor().execute(
        """
        INSERT INTO player_week BY NAME
        SELECT 2024 AS season, 1 AS week, 'REG' AS season_type, ? AS player_id,
               'Player 3' AS player_display_name, 'TE' AS position, 'TE' AS position_group,
               'BUF' AS team, 'KC' AS opponent_team,
               30.0 AS passing_yards, 1.0 AS passing_tds, 4.0 AS attempts, 3.0 AS completions,
               0.0 AS rushing_yards, 70.0 AS receiving_yards, 6.0 AS receptions, 8.0 AS targets,
               12.0 AS receiving_air_yards, 1.0 AS passing_cpoe, 0.5 AS passing_epa, 1 AS games
        """,
        [P3],
    )


def test_only_games_they_all_played_in(built_loader):
    _add_meeting(built_loader)
    payload = versus.player_versus([P2, P3], games="all", shared=True, loader=built_loader)

    shared = payload["shared_games"]
    assert shared["count"] == 1
    game = shared["games"][0]
    assert (game["season"], game["week"]) == (2024, 1)
    assert {game["home_team"], game["away_team"]} == {"KC", "BUF"}

    records = {p["gsis_id"]: p["record"] for p in payload["players"]}
    assert records[P2] == {"wins": 1, "losses": 0, "ties": 0}
    assert records[P3] == {"wins": 0, "losses": 1, "ties": 0}

    # Only that game's numbers: P2's KC row for 2024 week 1 (fixture row i=8).
    yards = _row(payload, "passing", "passing_yards")
    assert _cell(yards, P2)["value"] == 224
    assert _cell(yards, P3)["value"] == 30
    assert all(p["games"] == 1 for p in payload["players"])


def test_players_who_never_met_get_a_sentence_not_an_empty_sheet(built_loader):
    payload = versus.player_versus([P0, P1], shared=True, loader=built_loader)
    assert payload["shared_games"]["count"] == 0
    assert payload["sections"] == []
    # The page words the empty sheet from these two facts; no note restates them.
    assert payload["notes"] == []


def _add_qbr(loader) -> None:
    cur = loader.cursor()
    cur.execute(
        """
        CREATE OR REPLACE TABLE qbr_season AS
        SELECT * FROM (VALUES
          (2023, 'Regular', '3000', 80.0, 100.0),
          (2024, 'Regular', '3000', 50.0, 300.0),
          (2024, 'Playoffs', '3000', 99.0, 50.0),
          (2024, 'Regular', '3001', 61.5, 400.0)
        ) t(season, season_type, player_id, qbr_total, qb_plays)
        """
    )


def test_qbr_is_espns_number_for_one_season_and_marked_ours_when_pooled(built_loader):
    _add_qbr(built_loader)

    one = versus.player_versus([P0, P1], first=2024, last=2024, loader=built_loader)
    qbr = _row(one, "passing_efficiency", "qbr")
    assert _cell(qbr, P0)["value"] == 50.0 and _cell(qbr, P0)["pooled"] is False
    assert _cell(qbr, P1)["value"] == 61.5
    assert qbr["computed_by_us"] is False

    # Playoffs are their own season type, not folded into the regular season.
    playoffs = versus.player_versus([P0, P1], first=2024, last=2024, games="post", loader=built_loader)
    assert _cell(_row(playoffs, "passing_efficiency", "qbr"), P0)["value"] == 99.0

    pooled = versus.player_versus([P0, P1], first=2023, last=2024, loader=built_loader)
    qbr = _row(pooled, "passing_efficiency", "qbr")
    # Play-weighted, not the mean of 80 and 50.
    assert _cell(qbr, P0)["value"] == pytest.approx((80 * 100 + 50 * 300) / 400)
    assert _cell(qbr, P0)["pooled"] is True
    assert qbr["computed_by_us"] is True and "weighted" in qbr["formula"]


def test_the_endpoint_answers_and_never_claims_all_time(built_loader):
    from app import main

    client = TestClient(main.app)
    ok = client.get(f"/api/compare/players?ids={P0},{P1}&games=all")
    assert ok.status_code == 200
    body = ok.json()
    assert [p["gsis_id"] for p in body["players"]] == [P0, P1]
    assert "shared_games" not in body
    assert not FORBIDDEN.search(ok.text)

    assert client.get(f"/api/compare/players?ids={P0}").status_code == 422
    assert client.get(f"/api/compare/players?ids={P0},00-9999999").status_code == 404
    assert client.get(f"/api/compare/players?ids={P0},{P1}&games=preseason").status_code == 422
    assert client.get(f"/api/compare/players?ids={P0},{P1}&first=2024&last=2001").status_code == 422


def test_a_section_with_only_token_volume_is_held_back_and_named(built_loader):
    # One target in eight fixture games for P0: below one a game for both players.
    p5 = "00-0000005"
    built_loader.ensure("player_season_reg")
    cur = built_loader.cursor()
    cur.execute("UPDATE player_season_reg SET targets = 0, receptions = 0 WHERE player_id IN (?, ?)", [P0, p5])
    cur.execute("UPDATE player_season_reg SET targets = 1 WHERE player_id = ? AND season = 2024", [P0])
    payload = versus.player_versus([P0, p5], loader=built_loader)
    assert _section(payload, "receiving") is None
    assert any(note.startswith("Receiving is left out") for note in payload["notes"])
