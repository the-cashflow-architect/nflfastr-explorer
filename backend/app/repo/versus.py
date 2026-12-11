"""Players side by side over a span of seasons — the stat sheet on `/compare`.

The question this answers is the one a reference-site visitor brings to a versus
tool: "over these seasons, in these games, how did these players' numbers stack
up?" It is not the percentile view beside it, which places each player inside his
own position cohort. Here every number is the player's own, read or pooled from
the same files the player pages and leaderboards read.

Three rules decide every figure.

**Counts are summed; rates are computed from the sums.** Completion percentage over
eight seasons is eight seasons of completions over eight seasons of attempts, never
the mean of eight percentages (SPEC 0.7). The two rates upstream only publishes as
rates — CPOE and ESPN's QBR — are weighted by the volume they were measured over,
and the one of those that is not a model output of ours to pool (QBR) says so on
every cell where pooling happened.

**Each metric keeps its own window.** EPA and success rate exist from the first
season we hold; nflfastR's CPOE and air yards from the charting boundary; Next Gen
Stats and QBR later still. A span that starts before a metric's window gets a
sentence saying the earlier seasons hold no value — not a zero, and not a number
that quietly covers fewer seasons than the header claims.

**Absent is not zero.** A player with no rows in the span has no value, not 0. A
section where nobody on the sheet has any volume (a passing block for three
receivers) is left out of the payload, and a row nobody has a value for is too.

"Only games they all played in" narrows every source to the same set of games.
The box and EPA sources are matched game by game. Next Gen Stats and QBR are
published per week, not per game id, so they are matched on the regular-season
week; a playoff meeting is left out of those two rows, and the row says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Sequence

from .. import sources
from .percentiles import (
    ensure_source,
    first_present,
    regular_season_under_way,
    resolve_loader,
    table_columns,
)
from .players import _ensure_pbp_derived, slug_for
from .wp_splits import ROUND_LABEL, passer_rating

MAX_PLAYERS = 6
GamesKind = Literal["reg", "post", "all"]
GAMES_KINDS: tuple[GamesKind, ...] = ("reg", "post", "all")

#: How many meetings the payload lists. The stat sheet always pools every one of
#: them; this only bounds the list of links printed beneath it.
MAX_LISTED_GAMES = 60

#: A section shows when at least one player averaged this much of its volume per
#: game. Two quarterbacks would otherwise get a receiving block for five trick-play
#: targets in eight seasons, and a defense block for tackles after interceptions.
#: What is held back is named in the notes, not dropped silently.
MIN_VOLUME_PER_GAME = 1.0

_EPA_TABLE = "derived_player_game_epa"
_PID_COLUMNS = ("player_id", "gsis_id", "player_gsis_id")


class VersusRequestError(ValueError):
    """A request the sheet cannot answer as asked — the router's 422."""


class UnknownPlayers(LookupError):
    """One or more ids that are not players — the router's 404."""

    def __init__(self, ids: Sequence[str]) -> None:
        super().__init__(", ".join(ids))
        self.ids = list(ids)


# --- what is summed ----------------------------------------------------------------

#: Box-score columns, by the name this module uses for them, with every spelling
#: upstream has used. The first one present wins (see `first_present`).
_BOX: dict[str, tuple[str, ...]] = {
    "games": ("games",),
    "completions": ("completions",),
    "attempts": ("attempts", "passing_attempts", "pass_attempts"),
    "passing_yards": ("passing_yards",),
    "passing_tds": ("passing_tds",),
    "interceptions": ("passing_interceptions", "interceptions"),
    "sacks": ("sacks_suffered", "sacks"),
    "sack_yards": ("sack_yards_lost", "sack_yards"),
    "carries": ("carries", "rushing_attempts", "rush_atts"),
    "rushing_yards": ("rushing_yards",),
    "rushing_tds": ("rushing_tds",),
    "rushing_fumbles_lost": ("rushing_fumbles_lost",),
    "targets": ("targets",),
    "receptions": ("receptions",),
    "receiving_yards": ("receiving_yards",),
    "receiving_tds": ("receiving_tds",),
    "receiving_yards_after_catch": ("receiving_yards_after_catch",),
    "receiving_air_yards": ("receiving_air_yards",),
    "def_tackles_solo": ("def_tackles_solo",),
    "def_tackles_assist": ("def_tackles_with_assist", "def_tackle_assists"),
    "def_tackles_for_loss": ("def_tackles_for_loss",),
    "def_sacks": ("def_sacks",),
    "def_qb_hits": ("def_qb_hits",),
    "def_interceptions": ("def_interceptions",),
    "def_pass_defended": ("def_pass_defended", "def_passes_defended"),
    "def_fumbles_forced": ("def_fumbles_forced", "def_forced_fumbles"),
}

_CPOE = ("passing_cpoe",)


@dataclass
class Totals:
    """Everything summed for one player. A missing key is a source with no rows."""

    box: dict[str, float | None] = field(default_factory=dict)
    #: role -> {"plays", "epa", "successes"}
    epa: dict[str, dict[str, float | None]] = field(default_factory=dict)
    cpoe_weighted: float | None = None
    cpoe_attempts: float | None = None
    ngs_weighted: float | None = None
    ngs_attempts: float | None = None
    qbr_weighted: float | None = None
    qbr_plays: float | None = None
    qbr_rows: int = 0

    def b(self, key: str) -> float | None:
        return self.box.get(key)

    def role(self, role: str, key: str) -> float | None:
        return self.epa.get(role, {}).get(key)


def _ratio(numerator: float | None, denominator: float | None, scale: float = 1.0) -> float | None:
    if numerator is None or not denominator:
        return None
    return numerator / denominator * scale


# --- the rows of the sheet ------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    id: str
    label: str
    unit: str
    decimals: int
    value: Callable[[Totals], float | None]
    #: Counts can be read per game; a rate is already per something.
    per_game: bool = False
    higher_is_better: bool = True
    computed_by_us: bool = False
    formula: str = ""
    definition: str = ""
    #: Only when narrower than the site's floor. Read from `sources`, never typed.
    first_season: int | None = None


@dataclass(frozen=True)
class Section:
    id: str
    label: str
    #: Whether a player has any volume here. A section nobody has volume in is
    #: left out — three receivers do not get a passing block of dashes and zeros.
    volume: Callable[[Totals], float | None]
    rows: tuple[Row, ...]


def _count(id: str, label: str, key: str, unit: str = "count", *, decimals: int = 0,
           higher: bool = True, definition: str = "") -> Row:
    return Row(id, label, unit, decimals, lambda t, k=key: t.b(k), per_game=True,
               higher_is_better=higher, definition=definition)


def _any_a(t: Totals) -> float | None:
    att, sacks = t.b("attempts"), t.b("sacks")
    yds, tds, ints, sack_yds = t.b("passing_yards"), t.b("passing_tds"), t.b("interceptions"), t.b("sack_yards")
    if None in (att, sacks, yds, tds, ints, sack_yds) or not (att + sacks):  # type: ignore[operator]
        return None
    # Sack yardage is stored positive in the current files and negative in older
    # ones; it is subtracted either way.
    return (yds + 20 * tds - 45 * ints - abs(sack_yds)) / (att + sacks)  # type: ignore[operator]


def _rating(t: Totals) -> float | None:
    parts = [t.b(k) for k in ("attempts", "completions", "passing_yards", "passing_tds", "interceptions")]
    if any(p is None for p in parts):
        return None
    return passer_rating(*parts)  # type: ignore[arg-type]


def _defence_volume(t: Totals) -> float | None:
    keys = ("def_tackles_solo", "def_tackles_assist", "def_sacks", "def_interceptions", "def_pass_defended")
    values = [t.b(k) for k in keys if t.b(k) is not None]
    return sum(values) if values else None  # type: ignore[arg-type]


_QBR_FORMULA = (
    "ESPN publishes Total QBR for one season (or one game) at a time. Across more "
    "than one, each published QBR is weighted by its action plays: "
    "SUM(QBR x plays) / SUM(plays). ESPN's own figure for the span would differ, "
    "because QBR is not a linear average of its parts."
)

SECTIONS: tuple[Section, ...] = (
    Section(
        "passing", "Passing", lambda t: t.b("attempts"),
        (
            _count("completions", "Completions", "completions"),
            _count("attempts", "Attempts", "attempts"),
            Row("completion_pct", "Completion %", "percent", 1,
                lambda t: _ratio(t.b("completions"), t.b("attempts"), 100)),
            _count("passing_yards", "Passing yards", "passing_yards", "yards"),
            Row("yards_per_attempt", "Yards per attempt", "yards", 1,
                lambda t: _ratio(t.b("passing_yards"), t.b("attempts"))),
            _count("passing_tds", "Touchdowns", "passing_tds"),
            _count("interceptions", "Interceptions", "interceptions", higher=False),
            Row("td_pct", "Touchdown %", "percent", 1,
                lambda t: _ratio(t.b("passing_tds"), t.b("attempts"), 100)),
            Row("int_pct", "Interception %", "percent", 1,
                lambda t: _ratio(t.b("interceptions"), t.b("attempts"), 100), higher_is_better=False),
            _count("sacks", "Times sacked", "sacks", higher=False),
            Row("passer_rating", "Passer rating", "rating", 1, _rating, computed_by_us=True,
                formula="The NFL's passer rating formula, applied to the summed completions, "
                        "attempts, yards, touchdowns and interceptions of the span."),
            Row("any_a", "Adjusted net yards per attempt", "yards", 2, _any_a, computed_by_us=True,
                formula="(passing yards + 20 x TD - 45 x INT - sack yards) / (attempts + sacks), "
                        "from the summed counts of the span."),
        ),
    ),
    Section(
        "passing_efficiency", "Passing efficiency",
        lambda t: t.role("passer", "plays") or t.b("attempts"),
        (
            Row("dropbacks", "Dropbacks", "count", 0, lambda t: t.role("passer", "plays"), per_game=True,
                definition="Pass attempts, sacks and scrambles, from play-by-play."),
            Row("epa_per_dropback", "EPA per dropback", "epa", 3,
                lambda t: _ratio(t.role("passer", "epa"), t.role("passer", "plays")),
                definition="Expected points added per dropback: total EPA over total dropbacks."),
            Row("passing_epa", "Total EPA as passer", "epa", 1, lambda t: t.role("passer", "epa"),
                per_game=True,
                definition="nflfastR's qb_epa summed over every dropback in the span."),
            Row("success_rate_pass", "Success rate", "percent", 1,
                lambda t: _ratio(t.role("passer", "successes"), t.role("passer", "plays"), 100),
                definition="Share of dropbacks with positive expected points added."),
            Row("cpoe", "CPOE (nflfastR)", "percent", 1,
                lambda t: _ratio(t.cpoe_weighted, t.cpoe_attempts),
                first_season=sources.CHARTING_FIRST_SEASON,
                definition="Completion percentage over expected, from nflfastR's model, weighted "
                           "by attempts across seasons so the span is not a mean of seasons."),
            Row("ngs_cpoe", "CPOE (Next Gen Stats)", "percent", 1,
                lambda t: _ratio(t.ngs_weighted, t.ngs_attempts),
                first_season=sources.NGS_FIRST_SEASON,
                definition="Completion percentage above expectation from the NFL's tracking "
                           "model, weighted by attempts. A different model from nflfastR's."),
            Row("qbr", "Total QBR (ESPN)", "index", 1,
                lambda t: _ratio(t.qbr_weighted, t.qbr_plays),
                first_season=sources.QBR_FIRST_SEASON,
                formula=_QBR_FORMULA,
                definition="ESPN's Total QBR, 0 to 100, republished by nflverse."),
        ),
    ),
    Section(
        "rushing", "Rushing", lambda t: t.b("carries"),
        (
            _count("carries", "Carries", "carries"),
            _count("rushing_yards", "Rushing yards", "rushing_yards", "yards"),
            Row("yards_per_carry", "Yards per carry", "yards", 1,
                lambda t: _ratio(t.b("rushing_yards"), t.b("carries"))),
            _count("rushing_tds", "Touchdowns", "rushing_tds"),
            _count("rushing_fumbles_lost", "Fumbles lost", "rushing_fumbles_lost", higher=False),
            Row("epa_per_carry", "EPA per carry", "epa", 3,
                lambda t: _ratio(t.role("rusher", "epa"), t.role("rusher", "plays"))),
            Row("success_rate_rush", "Success rate", "percent", 1,
                lambda t: _ratio(t.role("rusher", "successes"), t.role("rusher", "plays"), 100),
                definition="Share of carries with positive expected points added."),
        ),
    ),
    Section(
        "receiving", "Receiving", lambda t: t.b("targets"),
        (
            _count("targets", "Targets", "targets"),
            _count("receptions", "Receptions", "receptions"),
            Row("catch_rate", "Catch rate", "percent", 1,
                lambda t: _ratio(t.b("receptions"), t.b("targets"), 100)),
            _count("receiving_yards", "Receiving yards", "receiving_yards", "yards"),
            Row("yards_per_reception", "Yards per reception", "yards", 1,
                lambda t: _ratio(t.b("receiving_yards"), t.b("receptions"))),
            Row("yards_per_target", "Yards per target", "yards", 1,
                lambda t: _ratio(t.b("receiving_yards"), t.b("targets"))),
            _count("receiving_tds", "Touchdowns", "receiving_tds"),
            Row("yac", "Yards after catch", "yards", 0, lambda t: t.b("receiving_yards_after_catch"),
                per_game=True, first_season=sources.CHARTING_FIRST_SEASON),
            Row("air_yards", "Air yards", "yards", 0, lambda t: t.b("receiving_air_yards"),
                per_game=True, first_season=sources.CHARTING_FIRST_SEASON),
            Row("epa_per_target", "EPA per target", "epa", 3,
                lambda t: _ratio(t.role("receiver", "epa"), t.role("receiver", "plays"))),
        ),
    ),
    Section(
        "defense", "Defense", _defence_volume,
        (
            _count("def_tackles_solo", "Solo tackles", "def_tackles_solo"),
            _count("def_tackles_assist", "Assisted tackles", "def_tackles_assist"),
            _count("def_tackles_for_loss", "Tackles for loss", "def_tackles_for_loss"),
            _count("def_sacks", "Sacks", "def_sacks", decimals=1),
            _count("def_qb_hits", "QB hits", "def_qb_hits"),
            _count("def_interceptions", "Interceptions", "def_interceptions"),
            _count("def_pass_defended", "Passes defended", "def_pass_defended"),
            _count("def_fumbles_forced", "Forced fumbles", "def_fumbles_forced"),
        ),
    ),
)


# --- reading the sources -------------------------------------------------------------


def _col_expr(columns: frozenset[str], candidates: Sequence[str], alias: str, prefix: str = "") -> str:
    column = first_present(columns, candidates)
    if column is None:
        return f'NULL::DOUBLE AS "{alias}"'
    return f'CAST({prefix}"{column}" AS DOUBLE) AS "{alias}"'


def _box_select(columns: frozenset[str], prefix: str, *, one_game_per_row: bool) -> list[str]:
    exprs = []
    for key, candidates in _BOX.items():
        if key == "games" and one_game_per_row:
            # A weekly row is one game. The weekly file has no `games` column to
            # read, and summing a column of ones is how the season files count.
            exprs.append('1.0::DOUBLE AS "games"')
            continue
        exprs.append(_col_expr(columns, candidates, key, prefix))
    exprs.append(_col_expr(columns, _CPOE, "cpoe", prefix))
    return exprs


_GAME_JOIN = """
    g.season = w.season AND CAST(g.week AS INTEGER) = CAST(w.week AS INTEGER)
    AND ((g.home_team = w."{team}" AND g.away_team = w."{opp}")
      OR (g.away_team = w."{team}" AND g.home_team = w."{opp}"))
"""


def _game_type_sql(kind: GamesKind, column: str = "game_type") -> str:
    if kind == "reg":
        return f"{column} = 'REG'"
    if kind == "post":
        return f"{column} <> 'REG'"
    return "TRUE"


@dataclass
class _Frame:
    """The per-player box rows for a request, as SQL, before aggregation."""

    sql: str
    params: list[Any]


def _season_frame(loader: Any, ids: list[str], first: int, last: int, kind: GamesKind) -> _Frame | None:
    tables = {"reg": ["player_season_reg"], "post": ["player_season_post"],
              "all": ["player_season_reg", "player_season_post"]}[kind]
    parts: list[str] = []
    params: list[Any] = []
    for source_id in tables:
        if not ensure_source(loader, source_id):
            continue
        table = sources.get(source_id).table
        columns = table_columns(loader, table)
        pid = first_present(columns, _PID_COLUMNS)
        team = first_present(columns, ("team", "recent_team"))
        if pid is None:
            continue
        select = [f'CAST("{pid}" AS VARCHAR) AS pid', "CAST(season AS INTEGER) AS season",
                  f'CAST("{team}" AS VARCHAR) AS team' if team else "NULL::VARCHAR AS team",
                  *_box_select(columns, "", one_game_per_row=False)]
        parts.append(
            f"SELECT {', '.join(select)} FROM {table} "
            f'WHERE CAST("{pid}" AS VARCHAR) IN (SELECT unnest(?)) AND season BETWEEN ? AND ?'
        )
        params.extend([ids, first, last])
    if not parts:
        return None
    return _Frame(" UNION ALL ".join(parts), params)


def _week_frame(loader: Any, ids: list[str], game_ids: list[str]) -> _Frame | None:
    columns = table_columns(loader, "player_week")
    pid = first_present(columns, _PID_COLUMNS)
    team = first_present(columns, ("team", "recent_team"))
    opp = first_present(columns, ("opponent_team", "opponent"))
    if pid is None or team is None or opp is None:
        return None
    select = [f'CAST(w."{pid}" AS VARCHAR) AS pid', "CAST(w.season AS INTEGER) AS season",
              f'CAST(w."{team}" AS VARCHAR) AS team',
              *_box_select(columns, "w.", one_game_per_row=True)]
    sql = (
        f"SELECT {', '.join(select)} FROM player_week w JOIN games g ON "
        + _GAME_JOIN.format(team=team, opp=opp)
        + f' WHERE CAST(w."{pid}" AS VARCHAR) IN (SELECT unnest(?)) AND g.game_id IN (SELECT unnest(?))'
    )
    return _Frame(sql, [ids, game_ids])


def _box_totals(loader: Any, frame: _Frame) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    sums = [f'sum("{key}") AS "{key}"' for key in _BOX]
    sql = f"""
        WITH f AS ({frame.sql})
        SELECT pid,
               count(DISTINCT season) AS seasons,
               min(season) AS first_season,
               max(season) AS last_season,
               {', '.join(sums)},
               sum(cpoe * attempts) AS cpoe_weighted,
               sum(CASE WHEN cpoe IS NOT NULL THEN attempts END) AS cpoe_attempts
        FROM f GROUP BY pid
    """
    cur = loader.cursor()
    result = cur.execute(sql, frame.params)
    names = [d[0] for d in result.description]
    totals = {row[0]: dict(zip(names, row)) for row in result.fetchall()}

    team_rows = loader.cursor().execute(
        f"""
        WITH f AS ({frame.sql})
        SELECT pid, team, min(season) AS first_seen, max(season) AS last_seen
        FROM f WHERE team IS NOT NULL GROUP BY pid, team ORDER BY pid, first_seen, last_seen
        """,
        frame.params,
    ).fetchall()
    teams: dict[str, list[str]] = {}
    for pid, team, _first, _last in team_rows:
        teams.setdefault(pid, []).append(team)
    return totals, teams


def _epa_totals(
    loader: Any, ids: list[str], *, first: int, last: int, kind: GamesKind,
    game_ids: list[str] | None,
) -> dict[str, dict[str, dict[str, float | None]]] | None:
    if not _ensure_pbp_derived(loader, _EPA_TABLE):
        return None
    where = ["gsis_id IN (SELECT unnest(?))"]
    params: list[Any] = [ids]
    if game_ids is not None:
        where.append("game_id IN (SELECT unnest(?))")
        params.append(game_ids)
    else:
        where.append("season BETWEEN ? AND ?")
        params.extend([first, last])
        if kind != "all" and ensure_source(loader, "games"):
            # The play-derived table carries no season type. The schedule says which
            # games are which (the same fix the leaderboards needed — see
            # `leaders._run`).
            where.append(f"game_id IN (SELECT game_id FROM games WHERE {_game_type_sql(kind)})")
    rows = loader.cursor().execute(
        f"""
        SELECT gsis_id, role, sum(plays), sum(CAST(epa_total AS DOUBLE)), sum(successes)
        FROM {_EPA_TABLE} WHERE {' AND '.join(where)} GROUP BY gsis_id, role
        """,
        params,
    ).fetchall()
    out: dict[str, dict[str, dict[str, float | None]]] = {}
    for pid, role, plays, epa, successes in rows:
        out.setdefault(pid, {})[role] = {
            "plays": float(plays) if plays is not None else None,
            "epa": float(epa) if epa is not None else None,
            "successes": float(successes) if successes is not None else None,
        }
    return out


def _week_keys_sql(alias_season: str, alias_week: str) -> str:
    return f"(CAST({alias_season} AS VARCHAR) || '-' || CAST(CAST({alias_week} AS INTEGER) AS VARCHAR))"


def _ngs_totals(
    loader: Any, ids: list[str], *, first: int, last: int, kind: GamesKind,
    reg_weeks: list[str] | None,
) -> dict[str, tuple[float | None, float | None]]:
    if not ensure_source(loader, "ngs_passing"):
        return {}
    columns = table_columns(loader, "ngs_passing")
    pid = first_present(columns, ("player_gsis_id", "gsis_id", "player_id"))
    cpoe = first_present(columns, ("completion_percentage_above_expectation",))
    att = first_present(columns, ("attempts", "pass_attempts"))
    if pid is None or cpoe is None or att is None or "season" not in columns:
        return {}
    where = [f'CAST("{pid}" AS VARCHAR) IN (SELECT unnest(?))']
    params: list[Any] = [ids]
    if "week" in columns:
        # NGS ships a season-total row (week 0) beside the weekly ones; pooling the
        # weeks and the total would count every attempt twice.
        where.append("week > 0")
    if reg_weeks is not None:
        if "week" not in columns:
            return {}
        where.append(f"{_week_keys_sql('season', 'week')} IN (SELECT unnest(?))")
        params.append(reg_weeks)
        if "season_type" in columns:
            where.append("season_type = 'REG'")
    else:
        where.append("season BETWEEN ? AND ?")
        params.extend([first, last])
        if kind != "all" and "season_type" in columns:
            where.append("season_type = ?")
            params.append("REG" if kind == "reg" else "POST")
    rows = loader.cursor().execute(
        f"""
        SELECT CAST("{pid}" AS VARCHAR),
               sum(CAST("{cpoe}" AS DOUBLE) * CAST("{att}" AS DOUBLE)),
               sum(CASE WHEN "{cpoe}" IS NOT NULL THEN CAST("{att}" AS DOUBLE) END)
        FROM ngs_passing WHERE {' AND '.join(where)} GROUP BY 1
        """,
        params,
    ).fetchall()
    return {pid_: (w, a) for pid_, w, a in rows}


def _espn_ids(loader: Any, ids: list[str]) -> dict[int, str]:
    rows = loader.cursor().execute(
        """
        SELECT gsis_id, TRY_CAST(TRY_CAST(espn_id AS DOUBLE) AS BIGINT)
        FROM players WHERE gsis_id IN (SELECT unnest(?))
        """,
        [ids],
    ).fetchall()
    return {int(e): g for g, e in rows if e is not None}


def _qbr_totals(
    loader: Any, ids: list[str], *, first: int, last: int, kind: GamesKind,
    reg_weeks: list[str] | None,
) -> dict[str, tuple[float | None, float | None, int]]:
    source = "qbr_week" if reg_weeks is not None else "qbr_season"
    if not ensure_source(loader, source):
        return {}
    espn = _espn_ids(loader, ids)
    if not espn:
        return {}
    where = ["TRY_CAST(TRY_CAST(player_id AS DOUBLE) AS BIGINT) IN (SELECT unnest(?))",
             "qbr_total IS NOT NULL", "qb_plays IS NOT NULL"]
    params: list[Any] = [list(espn)]
    if reg_weeks is not None:
        where.append("season_type = 'Regular'")
        where.append(f"{_week_keys_sql('season', 'game_week')} IN (SELECT unnest(?))")
        params.append(reg_weeks)
    else:
        where.append("season BETWEEN ? AND ?")
        params.extend([first, last])
        if kind != "all":
            where.append("season_type = ?")
            params.append("Regular" if kind == "reg" else "Playoffs")
    rows = loader.cursor().execute(
        f"""
        SELECT TRY_CAST(TRY_CAST(player_id AS DOUBLE) AS BIGINT),
               sum(CAST(qbr_total AS DOUBLE) * CAST(qb_plays AS DOUBLE)),
               sum(CAST(qb_plays AS DOUBLE)),
               count(*)
        FROM {source} WHERE {' AND '.join(where)} GROUP BY 1
        """,
        params,
    ).fetchall()
    return {espn[int(e)]: (w, p, int(n)) for e, w, p, n in rows if e is not None and int(e) in espn}


# --- the games they all played in ---------------------------------------------------


def _shared_games(
    loader: Any, ids: list[str], *, first: int, last: int, kind: GamesKind
) -> tuple[list[dict[str, Any]], dict[tuple[str, str], str]] | None:
    """Every game each player on the sheet has a row in, and each one's team in it.

    None when the sources that can answer this are not loaded — a different answer
    from an empty list, which means they never shared a field.
    """
    if not (ensure_source(loader, "player_week") and ensure_source(loader, "games")):
        return None
    columns = table_columns(loader, "player_week")
    pid = first_present(columns, _PID_COLUMNS)
    team = first_present(columns, ("team", "recent_team"))
    opp = first_present(columns, ("opponent_team", "opponent"))
    if pid is None or team is None or opp is None:
        return None
    game_columns = table_columns(loader, "games")
    gameday = "CAST(g.gameday AS VARCHAR)" if "gameday" in game_columns else "NULL"
    cur = loader.cursor()
    pw_sql = (
        f'SELECT DISTINCT CAST(w."{pid}" AS VARCHAR) AS pid, g.game_id, CAST(w."{team}" AS VARCHAR) AS team '
        "FROM player_week w JOIN games g ON " + _GAME_JOIN.format(team=team, opp=opp)
        + f' WHERE CAST(w."{pid}" AS VARCHAR) IN (SELECT unnest(?)) AND w.season BETWEEN ? AND ?'
        + f" AND {_game_type_sql(kind, 'g.game_type')}"
    )
    params = [ids, first, last]
    shared = cur.execute(
        f"""
        WITH pw AS ({pw_sql}),
        common AS (SELECT game_id FROM pw GROUP BY game_id HAVING count(DISTINCT pid) = ?)
        SELECT g.game_id, CAST(g.season AS INTEGER), CAST(g.week AS INTEGER), g.game_type,
               g.home_team, g.away_team, g.home_score, g.away_score, {gameday}
        FROM games g WHERE g.game_id IN (SELECT game_id FROM common)
        ORDER BY g.season, g.week
        """,
        [*params, len(ids)],
    ).fetchall()
    games = [
        {
            "game_id": gid, "href": f"/games/{gid}", "season": season, "week": week,
            "game_type": gtype,
            "round": None if gtype == "REG" else ROUND_LABEL.get(gtype, gtype),
            "home_team": home, "away_team": away,
            "home_score": hs, "away_score": as_, "gameday": day,
        }
        for gid, season, week, gtype, home, away, hs, as_, day in shared
    ]
    team_of: dict[tuple[str, str], str] = {}
    if games:
        rows = loader.cursor().execute(
            f"WITH pw AS ({pw_sql}) SELECT pid, game_id, team FROM pw WHERE game_id IN (SELECT unnest(?))",
            [*params, [g["game_id"] for g in games]],
        ).fetchall()
        for p, gid, t in rows:
            team_of[(p, gid)] = t
    return games, team_of


def _record(pid: str, games: list[dict[str, Any]], team_of: dict[tuple[str, str], str]) -> dict[str, int]:
    wins = losses = ties = 0
    for game in games:
        team = team_of.get((pid, game["game_id"]))
        hs, as_ = game["home_score"], game["away_score"]
        if team is None or hs is None or as_ is None:
            continue
        mine, theirs = (hs, as_) if team == game["home_team"] else (as_, hs)
        if mine > theirs:
            wins += 1
        elif mine < theirs:
            losses += 1
        else:
            ties += 1
    return {"wins": wins, "losses": losses, "ties": ties}


# --- the sheet -----------------------------------------------------------------------


def _available_window(loader: Any) -> tuple[int, int | None]:
    last = None
    if ensure_source(loader, "player_season_reg"):
        row = loader.cursor().execute("SELECT max(season) FROM player_season_reg").fetchone()
        last = int(row[0]) if row and row[0] is not None else None
    return sources.FIRST_SEASON, last


def _career_window(loader: Any, ids: list[str]) -> tuple[int | None, int | None]:
    """The seasons these players have rows in, so an unset span means their careers."""
    if not ensure_source(loader, "player_season_reg"):
        return None, None
    columns = table_columns(loader, "player_season_reg")
    pid = first_present(columns, _PID_COLUMNS)
    if pid is None:
        return None, None
    row = loader.cursor().execute(
        f'SELECT min(season), max(season) FROM player_season_reg WHERE CAST("{pid}" AS VARCHAR) IN (SELECT unnest(?))',
        [ids],
    ).fetchone()
    if not row or row[0] is None:
        return None, None
    return int(row[0]), int(row[1])


def _identities(loader: Any, ids: list[str]) -> dict[str, dict[str, Any]]:
    rows = loader.cursor().execute(
        """
        SELECT gsis_id, display_name, position, position_group, headshot, latest_team
        FROM players WHERE gsis_id IN (SELECT unnest(?))
        """,
        [ids],
    ).fetchall()
    return {
        r[0]: {
            "gsis_id": r[0], "display_name": r[1], "position": r[2], "position_group": r[3],
            "headshot": r[4], "latest_team": r[5],
            "href": f"/players/{r[0]}/{slug_for(r[1]) or ''}".rstrip("/"),
        }
        for r in rows
    }


def _clean(value: float | None, decimals: int) -> float | None:
    if value is None:
        return None
    return round(float(value), decimals + 2)


def _window_note(row: Row, first: int) -> str | None:
    floor = row.first_season
    if floor is None or first >= floor:
        return None
    return (
        f"Measured from {floor}. The seasons of this span before then hold no value "
        "for it — not a zero — so this row covers fewer seasons than the header."
    )


def player_versus(
    ids: Sequence[str],
    *,
    first: int | None = None,
    last: int | None = None,
    games: GamesKind = "reg",
    shared: bool = False,
    loader: Any = None,
) -> dict[str, Any]:
    loader = resolve_loader(loader)
    wanted: list[str] = []
    for raw in ids:
        pid = raw.strip()
        if pid and pid not in wanted:
            wanted.append(pid)
    if len(wanted) < 2:
        raise VersusRequestError("Name at least two players to compare.")
    if len(wanted) > MAX_PLAYERS:
        raise VersusRequestError(f"At most {MAX_PLAYERS} players fit side by side.")
    if games not in GAMES_KINDS:
        raise VersusRequestError("games must be reg, post or all.")
    if not ensure_source(loader, "players"):
        raise VersusRequestError("The player list is not loaded yet.")

    identities = _identities(loader, wanted)
    missing = [pid for pid in wanted if pid not in identities]
    if missing:
        raise UnknownPlayers(missing)

    available_from, available_to = _available_window(loader)
    career_from, career_to = _career_window(loader, wanted)
    first = first if first is not None else (career_from or available_from)
    last = last if last is not None else (career_to or available_to or first)
    if first > last:
        raise VersusRequestError("The span's first season is after its last.")

    notes: list[str] = []
    shared_block: dict[str, Any] | None = None
    game_ids: list[str] | None = None
    reg_weeks: list[str] | None = None
    team_of: dict[tuple[str, str], str] = {}
    meetings: list[dict[str, Any]] = []

    if shared:
        found = _shared_games(loader, wanted, first=first, last=last, kind=games)
        if found is None:
            raise VersusRequestError("Game-by-game stats are not loaded, so shared games cannot be found.")
        meetings, team_of = found
        game_ids = [g["game_id"] for g in meetings]
        reg_weeks = sorted({f"{g['season']}-{g['week']}" for g in meetings if g["game_type"] == "REG"})
        shared_block = {
            "count": len(meetings),
            "games": meetings[-MAX_LISTED_GAMES:][::-1],
            "truncated": len(meetings) > MAX_LISTED_GAMES,
        }
        if any(g["game_type"] != "REG" for g in meetings):
            notes.append(
                "Next Gen Stats and ESPN's QBR are published by week rather than by game, "
                "and are matched here on regular-season weeks only; playoff meetings are "
                "in every other row but not in those two."
            )

    if shared and not game_ids:
        box: dict[str, dict[str, Any]] = {}
        teams: dict[str, list[str]] = {}
    else:
        frame = (
            _week_frame(loader, wanted, game_ids or [])
            if shared else _season_frame(loader, wanted, first, last, games)
        )
        box, teams = _box_totals(loader, frame) if frame is not None else ({}, {})

    epa = (
        _epa_totals(loader, wanted, first=first, last=last, kind=games, game_ids=game_ids)
        if not (shared and not game_ids) else {}
    )
    if epa is None:
        notes.append("The play-by-play figures (EPA, success rate) are not built in this deployment yet.")
        epa = {}
    ngs = _ngs_totals(loader, wanted, first=first, last=last, kind=games, reg_weeks=reg_weeks) \
        if not (shared and not reg_weeks) else {}
    qbr = _qbr_totals(loader, wanted, first=first, last=last, kind=games, reg_weeks=reg_weeks) \
        if not (shared and not reg_weeks) else {}

    totals: dict[str, Totals] = {}
    for pid in wanted:
        b = box.get(pid, {})
        t = Totals(
            box={k: (float(b[k]) if b.get(k) is not None else None) for k in _BOX},
            epa=epa.get(pid, {}),
            cpoe_weighted=b.get("cpoe_weighted"),
            cpoe_attempts=b.get("cpoe_attempts"),
        )
        if pid in ngs:
            t.ngs_weighted, t.ngs_attempts = ngs[pid]
        if pid in qbr:
            t.qbr_weighted, t.qbr_plays, t.qbr_rows = qbr[pid]
        totals[pid] = t

    players: list[dict[str, Any]] = []
    for pid in wanted:
        b = box.get(pid, {})
        entry = {
            **identities[pid],
            "teams": teams.get(pid, []),
            "seasons": int(b["seasons"]) if b.get("seasons") is not None else 0,
            "first_season": b.get("first_season"),
            "last_season": b.get("last_season"),
            "games": int(b["games"]) if b.get("games") is not None else 0,
        }
        if shared:
            entry["record"] = _record(pid, meetings, team_of)
        players.append(entry)
        if not b and not (shared and not game_ids):
            notes.append(
                f"{identities[pid]['display_name'] or pid} has no "
                f"{'playoff ' if games == 'post' else 'regular-season ' if games == 'reg' else ''}"
                f"games on file between {first} and {last}."
            )

    sections: list[dict[str, Any]] = []
    held_back: list[str] = []
    for section in SECTIONS:
        volumes = [(section.volume(totals[pid]) or 0, totals[pid].b("games") or 0) for pid in wanted]
        if not any(volume > 0 for volume, _games in volumes):
            continue
        if not any(games and volume / games >= MIN_VOLUME_PER_GAME for volume, games in volumes):
            held_back.append(section.label)
            continue
        rows: list[dict[str, Any]] = []
        for row in section.rows:
            values = []
            for pid in wanted:
                t = totals[pid]
                value = row.value(t)
                cell: dict[str, Any] = {"player_id": pid, "value": _clean(value, row.decimals)}
                if row.per_game:
                    played = t.b("games")
                    cell["per_game"] = _clean(_ratio(value, played), row.decimals + 1)
                if row.id == "qbr" and value is not None:
                    cell["pooled"] = t.qbr_rows > 1
                values.append(cell)
            if all(cell["value"] is None for cell in values):
                continue
            entry = {
                "id": row.id,
                "label": row.label,
                "unit": row.unit,
                "decimals": row.decimals,
                "higher_is_better": row.higher_is_better,
                "per_game": row.per_game,
                "computed_by_us": row.computed_by_us or (
                    row.id == "qbr" and any(cell.get("pooled") for cell in values)
                ),
                "values": values,
            }
            if row.formula:
                entry["formula"] = row.formula
            if row.definition:
                entry["definition"] = row.definition
            if row.first_season is not None:
                entry["first_season"] = row.first_season
            note = _window_note(row, first)
            if note:
                entry["window_note"] = note
            rows.append(entry)
        if rows:
            sections.append({"id": section.id, "label": section.label, "rows": rows})

    if held_back:
        names = " and ".join(held_back) if len(held_back) < 3 else ", ".join(held_back[:-1]) + " and " + held_back[-1]
        notes.append(
            f"{names} {'is' if len(held_back) == 1 else 'are'} left out: nobody here averaged one "
            "such play a game in this span. Each player's page has the full line."
        )

    under_way = [s for s in range(first, last + 1) if s == available_to and regular_season_under_way(loader, s)]
    if under_way:
        notes.append(
            f"The {under_way[0]} season is still being played; its figures run through the "
            "latest week loaded."
        )

    payload: dict[str, Any] = {
        "players": players,
        "span": {
            "first": first,
            "last": last,
            "games": games,
            "shared": shared,
            "available_first": available_from,
            "available_last": available_to,
            "career_first": career_from,
            "career_last": career_to,
        },
        "sections": sections,
        "notes": notes,
    }
    if shared_block is not None:
        payload["shared_games"] = shared_block
    return payload
