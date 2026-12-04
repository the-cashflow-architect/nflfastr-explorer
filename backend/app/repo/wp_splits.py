"""A quarterback season by season, inside a win-probability window, ranked.

The question this answers is the one RBSDM's slider exists for: how good was he
once the garbage time is taken out? And the follow-up nobody else answers on the
same screen: how good is that number?

Three ideas carry it.

**The window re-pools stored counts.** `derived_qb_game_wp` keeps one row per
quarterback, game and 5% win-probability bucket. A window is a range of buckets;
every figure is `SUM(numerator) / SUM(denominator)` over the rows inside it, so a
10-90% passer rating is the rating of the plays at 10-90%, not an average of
anything (SPEC 0.7).

**A number is ranked against peers measured the same way.** A 0.12 EPA per play
at 10-90% is compared with every qualified quarterback's EPA per play at 10-90%,
never with full-game figures. The cohort, its size, its seasons and its
qualification rule travel with the payload.

**QBR cannot be windowed, and says so.** It is ESPN's figure, computed from ESPN's
own play data with its own garbage-time discount. It is shown unfiltered beside the
filtered figures, ranked against the same quarterbacks' QBR, and flagged.
"""

from __future__ import annotations

import math
from statistics import quantiles
from typing import Any, Iterable, Sequence

from ..etl import derived, pbp_derive
from ..loader import SeasonBusy
from .percentiles import _percentile, ensure_source, resolve_loader

TABLE = "derived_qb_game_wp"

GAMES = ("reg", "post", "final")
SEASON_TYPE = {"reg": "REG", "post": "POST", "final": "POST"}

#: The NFL's own qualifier for its passing leaders, per team game. Used per team
#: game for a regular season, per game played for a postseason, and as a flat
#: bar for a single playoff game.
ATTEMPTS_PER_GAME = 14.0

#: Plays a row needs inside the window before it is ranked. Below this a rate is
#: shown but not given a percentile: nine plays at 10-90% is a hint, not a season.
MIN_WINDOW_PLAYS = {"reg": 100, "post": 20, "final": 10}

ROUND_NUMBER = {"WC": 1, "DIV": 2, "CON": 3, "SB": 4}
ROUND_LABEL = {
    "WC": "Wild Card",
    "DIV": "Divisional",
    "CON": "Conference Championship",
    "SB": "Super Bowl",
}

METRICS: tuple[dict[str, Any], ...] = (
    {"id": "qbr", "label": "QBR", "filterable": False},
    {"id": "epa_per_play", "label": "EPA per play", "filterable": True},
    {"id": "passer_rating", "label": "Passer rating", "filterable": True},
    {"id": "td_int", "label": "TD:INT", "filterable": True},
)

_NO_INT = math.inf


def passer_rating(attempts: float, completions: float, yards: float, tds: float, ints: float) -> float | None:
    """The NFL formula, from counts. None when there were no attempts."""
    if not attempts:
        return None

    def clamp(x: float) -> float:
        return min(max(x, 0.0), 2.375)

    return 100.0 * (
        clamp((completions / attempts - 0.3) * 5)
        + clamp((yards / attempts - 3) * 0.25)
        + clamp(tds / attempts * 20)
        + clamp(2.375 - ints / attempts * 25)
    ) / 6


def td_int_rank_value(tds: int, ints: int) -> float | None:
    """TD:INT for ranking. No interception with a touchdown ranks above any ratio;
    no touchdown and no interception has no ratio at all and is not ranked."""
    if ints:
        return tds / ints
    return _NO_INT if tds else None


def _window_sql(lo: int, hi: int) -> str:
    if lo <= 0 and hi >= 100:
        return "TRUE"
    first = lo // pbp_derive.WP_BUCKET_WIDTH
    last = hi // pbp_derive.WP_BUCKET_WIDTH - 1
    return f"(wp_bucket BETWEEN {int(first)} AND {int(last)})"


def _ensure_table(loader: Any) -> bool:
    try:
        derived.ensure(loader, pbp_derive.DERIVED_NAME, table=TABLE)
    except SeasonBusy:
        raise
    except Exception:  # noqa: BLE001 - availability, not failure; see ensure_source
        pass
    return loader.table_exists(TABLE)


def _season_states(loader: Any) -> tuple[dict[int, int], set[int], set[int]]:
    """Team games played per season, seasons whose regular season is under way,
    and seasons whose playoffs are not finished (no Super Bowl played yet)."""
    if not ensure_source(loader, "games"):
        return {}, set(), set()
    cur = loader.cursor()
    team_games = {
        int(season): int(played)
        for season, played in cur.execute(
            """
            SELECT season, max(played) FROM (
              SELECT season, team, count(*) AS played FROM (
                SELECT season, home_team AS team FROM games
                WHERE game_type = 'REG' AND home_score IS NOT NULL
                UNION ALL
                SELECT season, away_team FROM games
                WHERE game_type = 'REG' AND away_score IS NOT NULL
              ) GROUP BY season, team
            ) GROUP BY season
            """
        ).fetchall()
        if played
    }
    reg_open: set[int] = set()
    post_open: set[int] = set()
    for season, played, unplayed, sb in cur.execute(
        """
        SELECT season,
               count(*) FILTER (WHERE game_type = 'REG' AND home_score IS NOT NULL),
               count(*) FILTER (WHERE game_type = 'REG' AND home_score IS NULL),
               count(*) FILTER (WHERE game_type = 'SB' AND home_score IS NOT NULL)
        FROM games GROUP BY season
        """
    ).fetchall():
        if played and unplayed and not sb:
            reg_open.add(int(season))
        if played and not sb:
            post_open.add(int(season))
    return team_games, reg_open, post_open


def _units(loader: Any, games: str, lo: int, hi: int, gsis_id: str | None) -> list[dict[str, Any]]:
    """One row per ranked unit: a season (reg, post) or a playoff game (final)."""
    win = _window_sql(lo, hi)
    by_game = games == "final"
    key = "t.game_id" if by_game else "t.season"
    where = ["t.season_type = ?"]
    params: list[Any] = [SEASON_TYPE[games]]
    if gsis_id is not None:
        where.append("t.gsis_id = ?")
        params.append(gsis_id)
    rows = loader.cursor().execute(
        f"""
        SELECT t.gsis_id, t.season, {'t.game_id' if by_game else 'NULL'} AS game_id,
               arg_max(t.team, t.week) AS team, max(t.week) AS last_week,
               count(DISTINCT t.game_id) AS games,
               sum(t.plays) AS plays_all, sum(t.attempts) AS attempts_all,
               coalesce(sum(t.plays) FILTER (WHERE {win}), 0) AS plays,
               sum(t.epa_total) FILTER (WHERE {win}) AS epa,
               coalesce(sum(t.attempts) FILTER (WHERE {win}), 0) AS attempts,
               coalesce(sum(t.completions) FILTER (WHERE {win}), 0) AS completions,
               coalesce(sum(t.passing_yards) FILTER (WHERE {win}), 0) AS yards,
               coalesce(sum(t.pass_touchdowns) FILTER (WHERE {win}), 0) AS tds,
               coalesce(sum(t.interceptions) FILTER (WHERE {win}), 0) AS ints,
               coalesce(sum(t.sacks) FILTER (WHERE {win}), 0) AS sacks
        FROM {TABLE} t
        WHERE {' AND '.join(where)}
        GROUP BY t.gsis_id, t.season{', t.game_id' if by_game else ''}
        """,
        params,
    ).fetchall()
    out = []
    for r in rows:
        (gid, season, game_id, team, last_week, n_games, plays_all, att_all,
         plays, epa, att, cmp, yds, tds, ints, sacks) = r
        plays = int(plays or 0)
        att, cmp, tds, ints = int(att), int(cmp), int(tds), int(ints)
        epa = float(epa) if epa is not None and plays else None
        out.append({
            "gsis_id": gid,
            "season": int(season),
            "game_id": game_id,
            "team": team,
            "last_week": int(last_week) if last_week is not None else None,
            "games": int(n_games),
            "plays_all": int(plays_all or 0),
            "attempts_all": int(att_all or 0),
            "plays": plays,
            "epa": epa,
            "epa_per_play": (epa / plays) if epa is not None and plays else None,
            "attempts": att,
            "completions": cmp,
            "yards": float(yds or 0),
            "touchdowns": tds,
            "interceptions": ints,
            "sacks": int(sacks),
            "passer_rating": passer_rating(att, cmp, float(yds or 0), tds, ints),
            "_td_int": td_int_rank_value(tds, ints) if att else None,
        })
    return out


def _espn_ids(loader: Any, gsis_ids: Iterable[str]) -> dict[str, int]:
    ids = sorted({g for g in gsis_ids if g})
    if not ids or not ensure_source(loader, "players"):
        return {}
    rows = loader.cursor().execute(
        """
        SELECT gsis_id, TRY_CAST(TRY_CAST(espn_id AS DOUBLE) AS BIGINT)
        FROM players WHERE gsis_id IN (SELECT unnest(?))
        """,
        [ids],
    ).fetchall()
    return {g: int(e) for g, e in rows if e is not None}


def _qbr_lookup(loader: Any, games: str) -> dict[tuple, float]:
    """(espn_id, season) -> QBR for a season scope; (espn_id, season, round) for games."""
    source = "qbr_week" if games == "final" else "qbr_season"
    if not ensure_source(loader, source):
        return {}
    kind = "Regular" if games == "reg" else "Playoffs"
    cur = loader.cursor()
    if games == "final":
        rows = cur.execute(
            """
            SELECT TRY_CAST(TRY_CAST(player_id AS DOUBLE) AS BIGINT), season, game_week, qbr_total
            FROM qbr_week WHERE season_type = ? AND qbr_total IS NOT NULL
            """,
            [kind],
        ).fetchall()
        return {(int(e), int(s), int(w)): float(q) for e, s, w, q in rows if e is not None and w is not None}
    rows = cur.execute(
        """
        SELECT TRY_CAST(TRY_CAST(player_id AS DOUBLE) AS BIGINT), season, qbr_total
        FROM qbr_season WHERE season_type = ? AND qbr_total IS NOT NULL
        """,
        [kind],
    ).fetchall()
    return {(int(e), int(s)): float(q) for e, s, q in rows if e is not None}


def _game_info(loader: Any, game_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    if not game_ids or not ensure_source(loader, "games"):
        return {}
    rows = loader.cursor().execute(
        """
        SELECT game_id, game_type, home_team, away_team, home_score, away_score
        FROM games WHERE game_id IN (SELECT unnest(?))
        """,
        [list(game_ids)],
    ).fetchall()
    return {
        gid: {"game_type": gt, "home": h, "away": a, "home_score": hs, "away_score": as_}
        for gid, gt, h, a, hs, as_ in rows
    }


def _qualifies_volume(unit: dict[str, Any], games: str, team_games: dict[int, int]) -> bool:
    if games == "reg":
        tg = team_games.get(unit["season"])
        return tg is not None and unit["attempts_all"] >= ATTEMPTS_PER_GAME * tg
    if games == "post":
        return unit["attempts_all"] >= ATTEMPTS_PER_GAME * max(unit["games"], 1)
    return unit["attempts_all"] >= ATTEMPTS_PER_GAME


def _qualification_words(games: str, lo: int, hi: int) -> str:
    volume = {
        "reg": f"at least {ATTEMPTS_PER_GAME:g} pass attempts per team game (the NFL's qualifier for its passing leaders)",
        "post": f"at least {ATTEMPTS_PER_GAME:g} pass attempts per playoff game played",
        "final": f"at least {ATTEMPTS_PER_GAME:g} pass attempts in the game",
    }[games]
    window = "" if lo <= 0 and hi >= 100 else (
        f", and at least {MIN_WINDOW_PLAYS[games]} plays between {lo}% and {hi}% win probability"
    )
    unit = {"reg": "Regular seasons", "post": "Postseasons", "final": "Playoff games"}[games]
    return f"{unit} with {volume}{window}. Ranked against the same window."


def _scale(values: list[float]) -> dict[str, float | None]:
    """The 10th, 50th and 90th percentile of the cohort: what bad, typical and
    excellent look like in this window. A TD:INT with no interception ranks above
    every ratio, so a cut that lands among those has no number and is None."""
    if len(values) < 10:
        return {"p10": None, "median": None, "p90": None}
    ceiling = 1e9
    finite = sorted(ceiling if math.isinf(v) else v for v in values)
    q = quantiles(finite, n=10, method="inclusive")

    def keep(v: float) -> float | None:
        return None if v >= ceiling / 2 else v

    return {"p10": keep(q[0]), "median": keep(q[4]), "p90": keep(q[8])}


def player_wp_splits(
    gsis_id: str,
    *,
    games: str = "reg",
    lo: int = 0,
    hi: int = 100,
    loader: Any = None,
) -> dict[str, Any] | None:
    from .players import _identity_row  # local: players imports this module's siblings
    from .percentiles import position_group_for

    loader = resolve_loader(loader)
    if games not in GAMES:
        raise ValueError(f"games must be one of {GAMES}")
    if not (0 <= lo < hi <= 100):
        raise ValueError("Need 0 <= lo < hi <= 100.")
    if not ensure_source(loader, "players"):
        return None
    identity = _identity_row(loader, gsis_id)
    if identity is None:
        return None
    group = (position_group_for(loader, gsis_id) or identity.get("position_group") or "").upper()
    filtered = not (lo <= 0 and hi >= 100)

    payload: dict[str, Any] = {
        "gsis_id": gsis_id,
        "display_name": identity["display_name"],
        "position_group": group or None,
        "games": games,
        "lo": lo,
        "hi": hi,
        "filtered": filtered,
        "bucket_width": pbp_derive.WP_BUCKET_WIDTH,
        "computed_by_us": True,
        "method_note": (
            "EPA counts his dropbacks (passes, sacks, scrambles) and his own designed runs, "
            "charged nflfastR's quarterback EPA; kneels, spikes, aborted snaps and two-point "
            "tries are left out. Passer rating is the NFL formula over the attempts in the "
            "window. Win probability is nflfastR's, for his offence, at the snap."
        ),
        "qbr_note": (
            "QBR is ESPN's own figure for every play. It cannot be filtered by win "
            "probability, but ESPN already discounts garbage time inside it."
        ),
    }

    # The schedule first: the derived tables depend on it, and loading it after
    # them would mark them stale and rebuild them on the next request.
    ensure_source(loader, "games")
    if not _ensure_table(loader):
        payload["unavailable"] = {
            "reason": "The win-probability table has not been built in this deployment.",
            "why": "It is derived from play-by-play, which the build job produces season by season.",
        }
        return payload

    team_games, reg_open, post_open = _season_states(loader)
    open_seasons = reg_open if games == "reg" else post_open

    pool_units = _units(loader, games, lo, hi, None)
    mine = [u for u in pool_units if u["gsis_id"] == gsis_id]
    if games == "final":
        # His last playoff game of each season: the latest week he played.
        last: dict[int, dict[str, Any]] = {}
        for u in mine:
            if u["season"] not in last or (u["last_week"] or 0) > (last[u["season"]]["last_week"] or 0):
                last[u["season"]] = u
        mine = list(last.values())
    mine.sort(key=lambda u: u["season"])

    # QBR, joined through the player's ESPN id.
    espn = _espn_ids(loader, {u["gsis_id"] for u in pool_units})
    qbr = _qbr_lookup(loader, games)
    info = _game_info(loader, [u["game_id"] for u in pool_units if u["game_id"]]) if games == "final" else {}

    def qbr_for(u: dict[str, Any]) -> float | None:
        e = espn.get(u["gsis_id"])
        if e is None:
            return None
        if games == "final":
            g = info.get(u["game_id"])
            rnd = ROUND_NUMBER.get(g["game_type"]) if g else None
            return qbr.get((e, u["season"], rnd)) if rnd else None
        return qbr.get((e, u["season"]))

    for u in pool_units:
        u["qbr"] = qbr_for(u)

    # The cohort: finished units clearing the volume bar.
    volume_ok = [
        u for u in pool_units
        if _qualifies_volume(u, games, team_games)
        and not (games != "final" and u["season"] in open_seasons)
        and not (games == "final" and info.get(u["game_id"], {}).get("home_score") is None)
    ]
    window_ok = [u for u in volume_ok if u["plays"] >= MIN_WINDOW_PLAYS[games]]
    peers = {
        "qbr": [u["qbr"] for u in volume_ok if u["qbr"] is not None],
        "epa_per_play": [u["epa_per_play"] for u in window_ok if u["epa_per_play"] is not None],
        "passer_rating": [u["passer_rating"] for u in window_ok if u["passer_rating"] is not None],
        "td_int": [u["_td_int"] for u in window_ok if u["_td_int"] is not None],
    }
    seasons_of = {
        "qbr": [u["season"] for u in volume_ok if u["qbr"] is not None],
        "other": [u["season"] for u in window_ok],
    }

    rows = []
    for u in mine:
        vol = _qualifies_volume(u, games, team_games)
        win_ok = vol and u["plays"] >= MIN_WINDOW_PLAYS[games]
        pct: dict[str, float | None] = {}
        pct["qbr"] = _percentile(u["qbr"], peers["qbr"], True) if vol and u["qbr"] is not None else None
        for metric, value in (
            ("epa_per_play", u["epa_per_play"]),
            ("passer_rating", u["passer_rating"]),
            ("td_int", u["_td_int"]),
        ):
            pct[metric] = _percentile(value, peers[metric], True) if win_ok and value is not None else None
        row: dict[str, Any] = {
            "season": u["season"],
            "team": u["team"],
            "in_progress": u["season"] in open_seasons,
            "games": u["games"],
            "plays": u["plays"],
            "plays_all": u["plays_all"],
            "epa": u["epa"],
            "epa_per_play": u["epa_per_play"],
            "attempts": u["attempts"],
            "completions": u["completions"],
            "yards": u["yards"],
            "touchdowns": u["touchdowns"],
            "interceptions": u["interceptions"],
            "sacks": u["sacks"],
            "passer_rating": u["passer_rating"],
            "td_int": (u["touchdowns"] / u["interceptions"]) if u["interceptions"] else None,
            "qbr": u["qbr"],
            "percentiles": pct,
            "in_cohort": vol,
            "low_sample": vol and not win_ok,
        }
        if games == "final":
            g = info.get(u["game_id"])
            if g:
                home = g["home"] == u["team"]
                us, them = (g["home_score"], g["away_score"]) if home else (g["away_score"], g["home_score"])
                row["game"] = {
                    "game_id": u["game_id"],
                    "game_href": f"/games/{u['game_id']}",
                    "round": ROUND_LABEL.get(g["game_type"], g["game_type"]),
                    "opponent": g["away"] if home else g["home"],
                    "home_away": "home" if home else "away",
                    "team_score": us,
                    "opp_score": them,
                    "result": None if us is None or them is None else ("W" if us > them else "L" if us < them else "T"),
                }
        rows.append(row)

    if not rows:
        payload["note"] = {
            "reg": "No regular-season dropbacks on file for this player.",
            "post": "No playoff dropbacks on file for this player.",
            "final": "No playoff games on file for this player.",
        }[games]

    payload["rows"] = rows
    if rows:
        totals = {k: sum(r[k] for r in rows) for k in ("plays", "plays_all", "attempts", "completions", "touchdowns", "interceptions", "sacks", "games")}
        epa_vals = [r["epa"] for r in rows if r["epa"] is not None]
        epa_sum = sum(epa_vals) if epa_vals else None
        yards = sum(r["yards"] for r in rows)
        payload["total"] = {
            **totals,
            "yards": yards,
            "epa": epa_sum,
            "epa_per_play": (epa_sum / totals["plays"]) if epa_sum is not None and totals["plays"] else None,
            "passer_rating": passer_rating(totals["attempts"], totals["completions"], yards, totals["touchdowns"], totals["interceptions"]),
            "td_int": (totals["touchdowns"] / totals["interceptions"]) if totals["interceptions"] else None,
            "seasons": len(rows),
        }

    def span(seasons: list[int]) -> tuple[int | None, int | None]:
        return (min(seasons), max(seasons)) if seasons else (None, None)

    scale = []
    for metric in METRICS:
        values = peers[metric["id"]]
        first, last_s = span(seasons_of["qbr" if metric["id"] == "qbr" else "other"])
        entry = {
            "metric": metric["id"],
            "label": metric["label"],
            "filterable": metric["filterable"],
            "n": len(values),
            "first_season": first,
            "last_season": last_s,
            **_scale(values),
        }
        if metric["id"] == "td_int" and values:
            entry["no_int_share"] = sum(1 for v in values if math.isinf(v)) / len(values)
        scale.append(entry)

    payload["cohort"] = {
        "unit": {"reg": "season", "post": "postseason", "final": "playoff game"}[games],
        "qualification": _qualification_words(games, lo, hi),
        "size": len(window_ok),
        "qbr_size": len(peers["qbr"]),
        "min_window_plays": MIN_WINDOW_PLAYS[games],
        "scale": scale,
        "computed_by_us": True,
    }
    return payload
