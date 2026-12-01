"""Keeping the built database between builds: when a kept copy is used, and when not.

No network and no real database: the "database" is a small file whose bytes say
which build wrote it, and the loader is a stand-in.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app import build as build_module
from app import build_cache


@pytest.fixture
def kept_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("BUILD_CACHE_DIR", str(tmp_path / "cache"))
    return tmp_path / "cache" / "gridiron"


def _database(tmp_path, text: str = "built"):
    path = tmp_path / "work" / "nflfastr.duckdb"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _age_the_kept_copy(kept_dir, days: int) -> None:
    note = kept_dir / "kept.json"
    raw = json.loads(note.read_text())
    raw["full_built_at"] = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    note.write_text(json.dumps(raw))


# --- where, and whether --------------------------------------------------------


def test_with_nowhere_to_keep_it_nothing_is_kept_and_nothing_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("BUILD_CACHE_DIR", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    database = _database(tmp_path)
    assert build_cache.directory() is None
    assert build_cache.save(str(database), built_from_nothing=True).startswith("not kept")
    restored, said = build_cache.restore(str(tmp_path / "elsewhere.duckdb"))
    assert restored is False and "building everything" in said


def test_the_hosts_kept_directory_is_used_when_none_is_named(tmp_path, monkeypatch):
    monkeypatch.delenv("BUILD_CACHE_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert build_cache.directory() == tmp_path / "xdg" / "gridiron"


def test_a_kept_database_comes_back_for_the_next_build(tmp_path, kept_dir):
    database = _database(tmp_path, "last week's build")
    assert "kept in" in build_cache.save(str(database), built_from_nothing=True)

    fresh_checkout = tmp_path / "next" / "data" / "nflfastr.duckdb"
    restored, said = build_cache.restore(str(fresh_checkout))
    assert restored is True
    assert fresh_checkout.read_text() == "last week's build"
    assert "finished seasons are not fetched again" in said


def test_a_database_already_in_place_is_never_replaced(tmp_path, kept_dir):
    """On a machine that keeps its own database, that one is the newer truth."""
    build_cache.save(str(_database(tmp_path, "kept")), built_from_nothing=True)
    local = tmp_path / "local.duckdb"
    local.write_text("mine")
    restored, said = build_cache.restore(str(local))
    assert restored is False and local.read_text() == "mine"
    assert "already in place" in said


def test_a_database_built_by_other_code_is_not_used(tmp_path, kept_dir, monkeypatch):
    """A kept database is the product of the files that shape the data. If any of
    them has changed, using it would serve a database no version of the code built."""
    build_cache.save(str(_database(tmp_path)), built_from_nothing=True)
    monkeypatch.setattr(build_cache, "code_fingerprint", lambda: "different-code")
    restored, said = build_cache.restore(str(tmp_path / "next.duckdb"))
    assert restored is False
    assert "code that shapes the data has changed" in said


def test_the_fingerprint_follows_the_files_that_shape_the_data(tmp_path, monkeypatch):
    app = tmp_path / "app"
    (app / "etl").mkdir(parents=True)
    (app / "sources.py").write_text("COLUMNS = ('a',)\n")
    (app / "etl" / "derive.py").write_text("SQL = 'select 1'\n")
    (app / "routers.py").write_text("# how a page is served, not what is stored\n")
    monkeypatch.setattr(build_cache, "_APP", app)
    monkeypatch.setattr(build_cache, "_SHAPING", ("sources.py", "etl"))

    before = build_cache.code_fingerprint()
    (app / "routers.py").write_text("# changed\n")
    assert build_cache.code_fingerprint() == before          # not a shaping file
    (app / "etl" / "derive.py").write_text("SQL = 'select 2'\n")
    assert build_cache.code_fingerprint() != before          # a derived table changed


def test_an_old_kept_database_is_passed_over_for_a_build_from_nothing(tmp_path, kept_dir):
    build_cache.save(str(_database(tmp_path)), built_from_nothing=True)
    _age_the_kept_copy(kept_dir, build_cache.BUILD_CACHE_MAX_AGE_DAYS + 5)
    target = tmp_path / "next.duckdb"
    restored, said = build_cache.restore(str(target))
    assert restored is False and not target.exists()
    assert "building everything" in said
    # But it is still there to fall back on.
    restored, _ = build_cache.restore(str(target), even_if_old=True)
    assert restored is True


def test_resuming_does_not_reset_when_it_was_last_built_from_nothing(tmp_path, kept_dir):
    database = _database(tmp_path)
    build_cache.save(str(database), built_from_nothing=True)
    _age_the_kept_copy(kept_dir, 10)
    aged = build_cache.read().full_built_at

    build_cache.save(str(database), built_from_nothing=False)
    assert build_cache.read().full_built_at == aged          # a refresh, not a rebuild
    build_cache.save(str(database), built_from_nothing=True)
    assert build_cache.read().age_days < 1                   # a rebuild resets it


def test_an_unreadable_note_means_nothing_is_kept(tmp_path, kept_dir):
    build_cache.save(str(_database(tmp_path)), built_from_nothing=True)
    (kept_dir / "kept.json").write_text("{not json")
    assert build_cache.read() is None
    restored, said = build_cache.restore(str(tmp_path / "next.duckdb"))
    assert restored is False and "nothing kept" in said


# --- the build job --------------------------------------------------------------


class _Loader:
    """Writes a file where the database goes, and fails as told."""

    builds: list[str] = []
    fail_from_nothing = False
    fail_always = False

    def __init__(self, path) -> None:
        self.path = path
        self.started_from = path.read_text() if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.started_from is None:
            path.write_text("from nothing")
        type(self).builds.append(self.started_from or "nothing")

    def ensure(self, source_id: str, through: int | None = None) -> None:
        cls = type(self)
        if cls.fail_always or (cls.fail_from_nothing and self.started_from is None):
            raise RuntimeError("500 from upstream")

    def disk_usage_bytes(self) -> int:
        return 0

    def close(self) -> None:
        if self.started_from is not None:
            self.path.write_text(self.started_from + " + this week")


@pytest.fixture
def job(tmp_path, kept_dir, monkeypatch):
    database = tmp_path / "checkout" / "data" / "nflfastr.duckdb"
    _Loader.builds = []
    _Loader.fail_from_nothing = False
    _Loader.fail_always = False
    monkeypatch.setattr(build_module, "duckdb_path", lambda: str(database))
    monkeypatch.setattr(build_module, "Loader", lambda building=True: _Loader(database))
    monkeypatch.setattr(build_module.derived, "build_all", lambda loader: {"t": "rebuilt"})
    monkeypatch.setattr(build_module.time, "sleep", lambda seconds: None)

    def new_checkout() -> None:
        if database.exists():
            database.unlink()

    return database, new_checkout


def test_the_second_build_starts_from_what_the_first_one_kept(job, kept_dir):
    database, new_checkout = job
    assert build_module.main([]) == 0
    assert _Loader.builds == ["nothing"]

    new_checkout()                       # the host's fresh checkout for the next deploy
    assert build_module.main([]) == 0
    assert _Loader.builds == ["nothing", "from nothing"]
    assert (kept_dir / "nflfastr.duckdb").read_text() == "from nothing + this week"


def test_a_failed_build_leaves_the_kept_database_alone(job, kept_dir):
    database, new_checkout = job
    assert build_module.main([]) == 0
    kept_before = (kept_dir / "nflfastr.duckdb").read_text()

    new_checkout()
    _Loader.fail_always = True
    assert build_module.main([]) == 1
    assert (kept_dir / "nflfastr.duckdb").read_text() == kept_before


def test_a_build_from_nothing_that_fails_falls_back_to_the_kept_database(job, kept_dir):
    """Past its age limit the kept database is passed over for a build from
    nothing — the fragile kind. If that fails, last month's base with this
    week's refresh on it is a better deploy than none, and the age is left as it
    was so the next build tries from nothing again."""
    database, new_checkout = job
    assert build_module.main([]) == 0
    _age_the_kept_copy(kept_dir, build_cache.BUILD_CACHE_MAX_AGE_DAYS + 5)
    aged = build_cache.read().full_built_at

    new_checkout()
    _Loader.builds = []
    _Loader.fail_from_nothing = True
    assert build_module.main([]) == 0
    assert _Loader.builds == ["nothing", "from nothing"]     # tried fresh, then fell back
    assert build_cache.read().full_built_at == aged


def test_a_partial_build_neither_uses_nor_replaces_the_kept_database(job, kept_dir):
    database, new_checkout = job
    assert build_module.main([]) == 0
    kept_before = (kept_dir / "nflfastr.duckdb").read_text()

    new_checkout()
    _Loader.builds = []
    assert build_module.main(["--only", "games"]) == 0
    assert _Loader.builds == ["nothing"]
    assert (kept_dir / "nflfastr.duckdb").read_text() == kept_before
