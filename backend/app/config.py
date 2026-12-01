"""Runtime configuration, driven by environment variables.

Every knob here exists because the defaults have to work on a small
container (Render's free tier is 512 MB) without the operator editing code.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# Origins allowed to call the API. Comma-separated; the local dev server is
# always included so `npm run dev` works without extra setup.
LOCAL_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


def cors_origins() -> list[str]:
    raw = os.environ.get("CORS_ORIGINS", "")
    configured = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    return list(dict.fromkeys(configured + LOCAL_ORIGINS))


def cors_origin_regex() -> str | None:
    """Optional regex for preview deploys (e.g. Vercel/Render branch URLs)."""
    return os.environ.get("CORS_ORIGIN_REGEX") or None


def data_dir() -> str:
    """Directory holding the database, the season caches and the scratch space."""
    path = Path(os.environ.get("DATA_DIR", "data")).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def latest_season() -> int:
    """The NFL season currently in progress or most recently played.

    A season is labelled by the calendar year it kicks off in and runs into
    February, so anything before March still belongs to the previous label.
    Files for a season that has not kicked off yet simply 404 and are skipped,
    which is why this can be a date calculation and not a configured constant.
    """
    override = os.environ.get("LATEST_SEASON")
    if override:
        try:
            return int(override)
        except ValueError:
            pass
    today = date.today()
    return today.year if today.month >= 3 else today.year - 1


# Persisted DuckDB file. Keeping the data on disk rather than in :memory:
# means a restart re-opens the existing tables instead of re-downloading
# every parquet file from nflverse, and keeps resident memory flat.
def duckdb_path() -> str:
    raw = os.environ.get("DUCKDB_PATH", "data/nflfastr.duckdb")
    path = Path(raw).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


# DuckDB sizes its buffer pool from total host RAM by default and cannot see a
# container's cgroup limit, so on a small instance it happily over-allocates
# and gets OOM-killed. Pin it, and give it a temp dir to spill into.
DUCKDB_MEMORY_LIMIT = os.environ.get("DUCKDB_MEMORY_LIMIT", "128MB")
DUCKDB_THREADS = _int_env("DUCKDB_THREADS", 1)

# Serving reads pages; building writes twenty-seven seasons of them. The write
# side needs more headroom than the read side, and the build runs as its own job,
# so the two get separate budgets rather than one compromise number that is too
# small to build with and too large to serve on.
DUCKDB_BUILD_MEMORY_LIMIT = os.environ.get("DUCKDB_BUILD_MEMORY_LIMIT", "256MB")

# Seconds to wait on an nflverse parquet download.
DOWNLOAD_TIMEOUT = _int_env("DOWNLOAD_TIMEOUT", 180)

# Attempts per file before giving up. A full build pulls around forty files and
# GitHub's asset CDN returns the occasional 502; without retries one flaky
# download ends a three-minute job.
DOWNLOAD_RETRIES = _int_env("DOWNLOAD_RETRIES", 4)

# The same, for the build job. Four attempts wait 1, 2 and 4 seconds between
# them — seven seconds in all — and on 1 December 2026 GitHub answered 500 for
# one file for longer than that: the build stopped at "Incomplete: injuries",
# the deploy failed, and the site kept its old data. The build is all or
# nothing across some six hundred files and now runs unattended every week, so
# it waits out a bad minute (1+2+4+8+16+32 seconds) rather than lose the week.
# Serving keeps the short number: a visitor's request must not hang for a minute.
DOWNLOAD_BUILD_RETRIES = _int_env("DOWNLOAD_BUILD_RETRIES", 7)

# How many times the build goes back for whatever failed, and how long it waits
# first. The same evening, a second deploy lost three different files to 500s,
# one of them for longer than the minute above — and every one answered
# normally a few minutes later. A source that fails on one season has loaded
# the seasons before it, so going back fetches only what is missing; that is
# cheap, and it is the difference between a late build and no build.
BUILD_RESUME_PASSES = _int_env("BUILD_RESUME_PASSES", 3)
BUILD_RESUME_PAUSE = _int_env("BUILD_RESUME_PAUSE", 60)

# Hard ceiling on an export. Without this, an unfiltered play-by-play export
# materialises the entire table in memory and takes the process down.
EXPORT_MAX_ROWS = _int_env("EXPORT_MAX_ROWS", 100_000)

# Rows per batch when streaming an export response.
EXPORT_CHUNK_ROWS = _int_env("EXPORT_CHUNK_ROWS", 5_000)


# Play-by-play is the one dataset too large to hold whole. The most recent
# seasons live permanently in the main database; older ones are materialised on
# demand into their own attached files and evicted by deleting them.
PBP_RESIDENT_SEASONS = _int_env("PBP_RESIDENT_SEASONS", 6)

# How many older seasons may be cached on disk at once. Two lets a visitor
# compare across seasons; a third concurrent request is refused rather than
# queued, because three simultaneous downloads is how a small instance dies.
PBP_CACHE_SEASONS = _int_env("PBP_CACHE_SEASONS", 2)

# The first season the site claims to cover. Below this we have no play data,
# and every leaderboard says so rather than implying an all-time list.
STATS_FIRST_SEASON = _int_env("STATS_FIRST_SEASON", 1999)
