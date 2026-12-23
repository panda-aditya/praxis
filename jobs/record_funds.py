"""Bring home the daily copies of the fund files, then save a full copy of each file now.

Usage: python jobs/record_funds.py [--root data/fund_files]

``ops/recorder`` copies the files every day on Cloudflare. This reads its private storage
through the ``cf`` command, which must be signed in. Its copies are added first, because the
log is a history in the order the files were fetched. If they can't be read, nothing is
saved. Exits with an error if any file could not be fetched or read.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from praxis.funds import snapshots  # noqa: E402

STORAGE = "praxis-recorder-copies"
DONE = "runs.txt"  # the runs already added, one key a line
PAGE = 1000  # the most keys one listing returns


def cf(*args: str) -> Any:
    exe = shutil.which("cf")
    if exe is None:
        raise SystemExit("the cf command isn't installed")
    got = subprocess.run([exe, *args], capture_output=True, check=False)
    try:
        return json.loads(got.stdout.decode("utf-8"))
    except ValueError:
        error = got.stderr.decode("utf-8", "replace").strip()[-300:]
        raise SystemExit(f"cf {' '.join(args[:3])} failed: {error}") from None


def bring_home(root: Path) -> None:
    ids = [n["id"] for n in cf("kv", "namespaces", "list") if n["title"] == STORAGE]
    if len(ids) != 1:
        raise SystemExit(f"found {len(ids)} storage namespaces named {STORAGE}")
    where = ("--namespace-id", ids[0])
    listed = cf("kv", "keys", "list", *where, "--limit", str(PAGE))
    if len(listed) >= PAGE:
        raise SystemExit("more runs than one listing holds: read the next pages too")
    path = root / DONE
    done = set(path.read_text(encoding="utf-8").split()) if path.exists() else set()
    keys = sorted(k["name"] for k in listed if k["name"] not in done)
    with ThreadPoolExecutor(4) as pool:
        for key, run in zip(
            keys, pool.map(lambda k: cf("kv", "keys", "get", k, *where), keys), strict=True
        ):
            added = snapshots.add_run(root, run)
            with path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(key + "\n")
            print(f"recorder run {key}: {added} copies added")
            for p in run["problems"]:
                print("  it reported", p)


def main() -> None:
    ap = argparse.ArgumentParser(description="Save the fund files.")
    ap.add_argument("--root", type=Path, default=REPO / "data" / "fund_files")
    args = ap.parse_args()
    bring_home(args.root)
    known = {(c.ticker, c.sha256) for c in snapshots.read_log(args.root)}
    copies, problems = snapshots.record(args.root, snapshots.every_file(), snapshots.http_fetch())
    new = sum((c.ticker, c.sha256) not in known for c in copies)
    print(f"{len(copies)} files fetched, {new} new, {len(problems)} problems")
    for p in problems:
        print("PROBLEM", p)
    if problems:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
