"""Keeping the built database from one build to the next.

In production the API has no disk: the host builds the database inside the
deploy, in a fresh checkout, so every deploy fetched all ~600 nflverse files
again — 27 seasons that cannot change, to pick up one week that did. That is
slow, and it is fragile: the build is all or nothing, and on 1 December 2026
two deploys in one evening were lost to server errors on single files.

The host does keep one directory between builds, the one named by
`XDG_CACHE_HOME`. So after a build that finished, the database is copied
there; before the next one, it is copied back, and the loader's own rule — a
finished season is never re-fetched — does the rest. A weekly refresh then
fetches about twenty files in place of six hundred.

Three things keep a kept database from being a wrong one.

**It is only used by the code that made it.** The database's shape and
contents are decided by the source registry, the loader and the derived
tables. If any of those files has changed, the kept copy is ignored and
everything is built again. A database that half-reflects two versions of the
code is worse than a slow build.

**It is rebuilt whole now and then.** Upstream does occasionally reissue old
seasons, and a file that is rewritten in place every week slowly grows. Past
`BUILD_CACHE_MAX_AGE_DAYS` since the last build from nothing, the next build
starts from nothing again.

**It is never the only way to build.** No directory, nothing in it, a file that
will not read: each is a full build, exactly as before, with the reason logged.
And if a build from nothing fails while a usable kept copy exists, the build
job falls back to it rather than lose the deploy (see `app.build`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import _int_env

logger = logging.getLogger(__name__)

# How long a kept database may go without a build from nothing.
BUILD_CACHE_MAX_AGE_DAYS = _int_env("BUILD_CACHE_MAX_AGE_DAYS", 30)

_APP = Path(__file__).resolve().parent
_DATABASE = "nflfastr.duckdb"
_NOTE = "kept.json"

#: The files that decide what is in the database. A change to any of them makes
#: a kept database one this code would not have built.
_SHAPING = ("sources.py", "loader.py", "etl", "repo/search.py", "../requirements.txt")


def directory() -> Path | None:
    """Where a database can be kept between builds, or None if nowhere.

    `BUILD_CACHE_DIR` for anyone who wants to name it; otherwise the host's own
    kept directory. Unset means a plain local run, which keeps its database in
    place and needs none of this.
    """
    root = os.environ.get("BUILD_CACHE_DIR") or os.environ.get("XDG_CACHE_HOME")
    return Path(root) / "gridiron" if root else None


def code_fingerprint() -> str:
    """A short hash of every file that shapes the data."""
    digest = hashlib.sha256()
    for entry in _SHAPING:
        path = (_APP / entry).resolve()
        files = sorted(path.rglob("*.py")) if path.is_dir() else [path]
        for file in files:
            if not file.is_file():
                continue
            digest.update(str(file.relative_to(_APP.parent)).encode())
            digest.update(file.read_bytes())
    return digest.hexdigest()[:16]


@dataclass(frozen=True)
class Kept:
    database: Path
    fingerprint: str
    #: The last time this database was built from nothing.
    full_built_at: datetime
    saved_at: datetime

    @property
    def age_days(self) -> float:
        return (datetime.now(timezone.utc) - self.full_built_at).total_seconds() / 86400


def read() -> Kept | None:
    """What is kept, or None. Anything unreadable is treated as nothing kept."""
    where = directory()
    if where is None:
        return None
    database, note = where / _DATABASE, where / _NOTE
    if not database.is_file() or not note.is_file():
        return None
    try:
        raw = json.loads(note.read_text())
        return Kept(
            database=database,
            fingerprint=str(raw["fingerprint"]),
            full_built_at=datetime.fromisoformat(raw["full_built_at"]),
            saved_at=datetime.fromisoformat(raw["saved_at"]),
        )
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("The note beside the kept database could not be read; ignoring both")
        return None


def restore(target: str, *, even_if_old: bool = False) -> tuple[bool, str]:
    """Copy the kept database to `target` if it may be used. Says what it did.

    Never replaces a database that is already there: on a machine that keeps
    its own, that one is the newer truth.
    """
    where = directory()
    if where is None:
        return False, "nowhere to keep a database between builds here, so building everything"
    if os.path.exists(target):
        return False, "a database is already in place, so it is used as it is"
    kept = read()
    if kept is None:
        return False, f"nothing kept in {where} yet, so building everything"
    if kept.fingerprint != code_fingerprint():
        return False, (
            "the code that shapes the data has changed since the kept database "
            "was built, so building everything"
        )
    if kept.age_days > BUILD_CACHE_MAX_AGE_DAYS and not even_if_old:
        return False, (
            f"the kept database was last built from nothing {kept.age_days:.0f} days "
            f"ago (limit {BUILD_CACHE_MAX_AGE_DAYS}), so building everything"
        )
    try:
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        partial = target + ".restoring"
        shutil.copyfile(kept.database, partial)
        os.replace(partial, target)
    except OSError as exc:
        return False, f"the kept database could not be copied ({exc}), so building everything"
    return True, (
        f"starting from the database kept {kept.saved_at:%Y-%m-%d %H:%M} UTC "
        f"({kept.database.stat().st_size / 1e6:.0f} MB, built from nothing "
        f"{kept.full_built_at:%Y-%m-%d}); finished seasons are not fetched again"
    )


def save(source: str, *, built_from_nothing: bool) -> str:
    """Keep the database a finished build produced. Says what it did.

    Written beside the old copy and swapped in, so a build that dies here leaves
    the previous one whole. Never raises: failing to keep a copy must not fail a
    build that otherwise succeeded.
    """
    where = directory()
    if where is None:
        return "not kept: nowhere to keep it between builds here"
    try:
        previous = read()
        now = datetime.now(timezone.utc)
        full_built_at = (
            now if built_from_nothing or previous is None else previous.full_built_at
        )
        where.mkdir(parents=True, exist_ok=True)
        partial = where / (_DATABASE + ".saving")
        shutil.copyfile(source, partial)
        os.replace(partial, where / _DATABASE)
        note = where / (_NOTE + ".saving")
        note.write_text(json.dumps({
            "fingerprint": code_fingerprint(),
            "full_built_at": full_built_at.isoformat(),
            "saved_at": now.isoformat(),
        }))
        os.replace(note, where / _NOTE)
    except OSError as exc:
        return f"not kept: {exc}"
    return (
        f"kept in {where} for the next build "
        f"({os.path.getsize(source) / 1e6:.0f} MB, built from nothing {full_built_at:%Y-%m-%d})"
    )
