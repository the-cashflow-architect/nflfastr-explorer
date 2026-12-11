"""`GET /api/compare/players` — the stat sheet behind `/compare`.

Thin: the sheet is built in `app.repo.versus`. This module owns the HTTP contract
and the response model the frontend's types are generated from. Blocks the repo
leaves out stay out (`response_model_exclude_unset`), and a value it set to null is
kept as null, which the page prints as an em dash.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ..loader import SeasonBusy
from ..repo import versus as versus_repo

router = APIRouter(prefix="/api", tags=["compare"])


class Record(BaseModel):
    wins: int
    losses: int
    ties: int


class VersusPlayer(BaseModel):
    gsis_id: str
    display_name: str | None = None
    href: str
    position: str | None = None
    position_group: str | None = None
    headshot: str | None = None
    latest_team: str | None = None
    teams: list[str]
    seasons: int
    first_season: int | None = None
    last_season: int | None = None
    games: int
    record: Record | None = None


class VersusCell(BaseModel):
    player_id: str
    value: float | None = None
    per_game: float | None = None
    #: QBR only: true when ESPN's figures for several seasons or games were weighted
    #: together by us rather than read as ESPN published them.
    pooled: bool | None = None


class VersusRow(BaseModel):
    id: str
    label: str
    unit: str
    decimals: int
    higher_is_better: bool
    per_game: bool
    computed_by_us: bool
    formula: str | None = None
    definition: str | None = None
    first_season: int | None = None
    window_note: str | None = None
    values: list[VersusCell]


class VersusSection(BaseModel):
    id: str
    label: str
    rows: list[VersusRow]


class VersusSpan(BaseModel):
    first: int
    last: int
    games: str
    shared: bool
    available_first: int
    available_last: int | None = None
    career_first: int | None = None
    career_last: int | None = None


class SharedGame(BaseModel):
    game_id: str
    href: str
    season: int
    week: int
    game_type: str
    round: str | None = None
    home_team: str
    away_team: str
    home_score: float | None = None
    away_score: float | None = None
    gameday: str | None = None


class SharedGames(BaseModel):
    count: int
    games: list[SharedGame]
    truncated: bool


class VersusResponse(BaseModel):
    players: list[VersusPlayer]
    span: VersusSpan
    sections: list[VersusSection]
    notes: list[str]
    shared_games: SharedGames | None = None


@router.get(
    "/compare/players",
    response_model=VersusResponse,
    response_model_exclude_unset=True,
)
def get_player_versus(
    ids: str = Query(description="Two to six gsis ids, comma separated."),
    first: int | None = Query(default=None, description="First season of the span; omit for the players' earliest."),
    last: int | None = Query(default=None, description="Last season of the span; omit for the players' latest."),
    games: str = Query(default="reg", pattern="^(reg|post|all)$", description="Regular season, playoffs, or both."),
    shared: bool = Query(default=False, description="Only games every player on the sheet appeared in."),
) -> Any:
    try:
        return versus_repo.player_versus(
            ids.split(","), first=first, last=last, games=games, shared=shared,  # type: ignore[arg-type]
        )
    except versus_repo.UnknownPlayers as exc:
        raise HTTPException(status_code=404, detail=f"No player with id {', '.join(exc.ids)}.") from None
    except versus_repo.VersusRequestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except SeasonBusy:
        raise HTTPException(
            status_code=503,
            detail="Another play-by-play season is still loading. Try again in a few seconds.",
        ) from None
