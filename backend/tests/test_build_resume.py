"""The build job goes back for what failed instead of giving up on the first pass.

No network and no database: the loader and the derived builds are stand-ins, and
the pause between passes is recorded rather than slept.
"""

from __future__ import annotations

import pytest

from app import build as build_module


class _Loader:
    """Fails `failures[source]` times for a source, then succeeds."""

    def __init__(self, failures: dict[str, int]) -> None:
        self.failures = dict(failures)
        self.calls: list[str] = []

    def ensure(self, source_id: str, through: int | None = None) -> None:
        self.calls.append(source_id)
        if self.failures.get(source_id, 0) > 0:
            self.failures[source_id] -= 1
            raise RuntimeError(f"500 for {source_id}")

    def disk_usage_bytes(self) -> int:
        return 0


@pytest.fixture
def job(monkeypatch):
    state = {"pauses": [], "derived": []}

    def run(failures: dict[str, int], derived_outcomes: list[dict[str, str]] | None = None):
        loader = _Loader(failures)
        outcomes = list(derived_outcomes or [{"team_standings": "rebuilt"}])

        def build_all(_loader):
            state["derived"].append(1)
            return outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]

        monkeypatch.setattr(build_module, "Loader", lambda building=True: loader)
        monkeypatch.setattr(build_module.derived, "build_all", build_all)
        monkeypatch.setattr(build_module.time, "sleep", lambda s: state["pauses"].append(s))
        code = build_module.main(["--only", "games", "injuries", "team_season"])
        return code, loader

    return run, state


def test_a_source_that_fails_once_is_fetched_on_the_way_back(job):
    """One file answering 500 for a minute must not cost the whole deploy.

    On 1 December 2026 two deploys in one evening ended "Incomplete: injuries"
    and "Incomplete: team_season" over files that answered normally minutes
    later, and the site kept its previous API both times.
    """
    run, state = job
    code, loader = run({"injuries": 1})
    assert code == 0
    # Everything once, then only the one that failed.
    assert loader.calls == ["games", "injuries", "team_season", "injuries"]
    assert len(state["pauses"]) == 1


def test_a_source_that_never_comes_back_still_fails_the_build(job):
    run, state = job
    code, loader = run({"injuries": 99})
    assert code == 1
    assert loader.calls.count("injuries") == 1 + build_module.BUILD_RESUME_PASSES
    assert loader.calls.count("games") == 1


def test_derived_tables_are_built_after_the_way_back_and_retried_themselves(job):
    run, state = job
    code, _ = run(
        {"team_season": 1},
        derived_outcomes=[
            {"pbp_derived": "failed", "team_standings": "rebuilt"},
            {"pbp_derived": "rebuilt", "team_standings": "current"},
        ],
    )
    assert code == 0
    assert len(state["derived"]) == 2


def test_the_real_loader_resumes_a_source_at_the_season_that_failed(built_loader, monkeypatch):
    """Going back is only cheap if `ensure` fetches what is missing and no more.

    A source that fails on one season has already loaded the ones before it. The
    second call must not download those again, and must leave every season there.
    """
    from app import loader as loader_module

    real = loader_module.Loader.download
    fetched: list[str] = []
    state = {"fail_next_2024": True}

    def flaky(self, url: str) -> str:
        if "2024" in url and state["fail_next_2024"]:
            state["fail_next_2024"] = False
            raise RuntimeError(f"Could not download {url} after 7 attempts")
        fetched.append(url)
        return real(self, url)

    monkeypatch.setattr(loader_module.Loader, "download", flaky)

    with pytest.raises(RuntimeError):
        built_loader.ensure("player_week")
    first_pass = list(fetched)
    assert first_pass and all("2024" not in url for url in first_pass)

    built_loader.ensure("player_week")
    second_pass = fetched[len(first_pass):]
    assert second_pass and all("2024" in url for url in second_pass)  # only what was missing

    seasons = {
        row[0] for row in built_loader.conn.execute(
            "SELECT DISTINCT season FROM player_week"
        ).fetchall()
    }
    assert seasons == {2001, 2024}
