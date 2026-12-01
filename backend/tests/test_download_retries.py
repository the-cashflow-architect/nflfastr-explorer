"""How long a download keeps trying, for the build and for a visitor's request.

No network: `requests.get` is replaced by a stand-in that answers 500 a set
number of times and then succeeds, and the waits between attempts are recorded
rather than slept.
"""

from __future__ import annotations

import pytest
import requests

from app import loader as loader_module

URL = "https://example.invalid/file.parquet"


class _Answer:
    def __init__(self, status: int) -> None:
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)

    def iter_content(self, chunk_size: int):
        yield b"data"


@pytest.fixture
def upstream(monkeypatch, tmp_path):
    """A server that fails `state["failures"]` times, then answers."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    state = {"failures": 0, "calls": 0, "waits": []}

    def fake_get(url, **kwargs):
        state["calls"] += 1
        return _Answer(500 if state["calls"] <= state["failures"] else 200)

    monkeypatch.setattr(loader_module.requests, "get", fake_get)
    monkeypatch.setattr(loader_module.time, "sleep", lambda seconds: state["waits"].append(seconds))
    return state


def _loader(tmp_path, *, building: bool):
    return loader_module.Loader(path=str(tmp_path / "data" / "t.duckdb"), building=building)


def test_the_build_waits_out_a_bad_minute_upstream(upstream, tmp_path):
    """Five 500s in a row — more than the old four attempts — and the build still gets the file.

    On 1 December 2026 one file answered 500 for about eight seconds, the build
    ended "Incomplete: injuries", and the deploy that would have refreshed the
    data failed.
    """
    upstream["failures"] = 5
    loader = _loader(tmp_path, building=True)
    try:
        path = loader.download(URL)
        assert open(path, "rb").read() == b"data"
        assert upstream["calls"] == 6
        assert upstream["waits"] == [1, 2, 4, 8, 16]
    finally:
        loader.close()


def test_a_request_gives_up_quickly_rather_than_hang(upstream, tmp_path):
    upstream["failures"] = 99
    loader = _loader(tmp_path, building=False)
    try:
        with pytest.raises(RuntimeError, match="after 4 attempts"):
            loader.download(URL)
        assert sum(upstream["waits"]) == 7
    finally:
        loader.close()


def test_a_missing_file_is_not_retried(upstream, tmp_path, monkeypatch):
    monkeypatch.setattr(loader_module.requests, "get", lambda url, **kw: _Answer(404))
    loader = _loader(tmp_path, building=True)
    try:
        with pytest.raises(requests.HTTPError):
            loader.download(URL)
        assert upstream["waits"] == []
    finally:
        loader.close()
