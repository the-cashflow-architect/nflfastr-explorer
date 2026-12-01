"""Build the fixture database and serve it, with no network at all.

    python -m scripts.serve_fixture                       # API on 127.0.0.1:8000
    python -m scripts.serve_fixture /tmp/fixture.duckdb --port 8000

This is the API the browser reviews run against (`npm run review`,
`review:native`, `review:seed`).

It exists because serving the fixture file with plain `uvicorn app.main:app` is
not the fixture at all. `build_fixture_db` teaches the loader that only two
seasons exist and that every download is a locally generated file — but those
lessons live in the process that built the file, not in the file. A fresh
`uvicorn` knows neither: it sees a database with twenty-five seasons "missing"
and a current season with nothing in it, and quietly downloads the real ones.
Measured on 1 December 2026, a review run that way pulled real play-by-play for
1999-2020 and real 2025-2026 figures into the "fixture", took most of a minute
on first visit to an old game, timed that page out, and passed on the second
try once the downloads had landed. A gate that depends on someone else's CDN,
and on which pages were opened first, is not a gate.

So this builds the file and then serves it from the same process, with the
same patches still in place: an address the fixture does not generate is a 404,
exactly as it is under test.

The numbers are generated, not real. Never point a deploy at this.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.serve_fixture", description=__doc__)
    parser.add_argument(
        "database",
        nargs="?",
        help="Where to write the fixture database (default: a fresh temporary directory).",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    target = (
        Path(args.database)
        if args.database
        else Path(tempfile.mkdtemp(prefix="gridiron-fixture-")) / "fixture.duckdb"
    )

    from scripts import build_fixture_db

    # Builds the file and leaves the fixture's patches installed in this process:
    # only the fixture seasons exist, and every download is a generated file.
    status = build_fixture_db.main(["build_fixture_db", str(target)])
    if status:
        return status

    import uvicorn

    print(f"\nServing the fixture on http://{args.host}:{args.port} — nothing here reaches the network.")
    uvicorn.run("app.main:app", host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
