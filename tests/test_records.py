"""The record checks CI runs: the v1 archive never changes, the new records only grow."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "jobs"))
from check_records import check_archive, check_grows, commit_of

TAG = "v1"
REQUIRED = ("archive/v1/README.md", "archive/v1/registry/trials.jsonl")


def git(repo: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false")
    subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)


def put(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def commit(repo: Path) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")
    return commit_of(repo, "HEAD")


@pytest.fixture
def archived(tmp_path: Path) -> tuple[Path, str]:
    """A repository tagged with v1's records in place, which are then moved."""
    git(tmp_path, "init", "-q")
    put(tmp_path, "archive/v1/README.md", "what it was\n")
    put(tmp_path, "registry/trials.jsonl", "a\n")
    put(tmp_path, "journal/live.jsonl", "b\n")
    put(tmp_path, "reports/portfolio.md", "c\n")
    put(tmp_path, "praxis/code.py", "pass\n")
    tagged = commit(tmp_path)
    git(tmp_path, "tag", TAG)
    for d in ("registry", "journal", "reports"):
        git(tmp_path, "mv", d, f"archive/v1/{d}")
    git(tmp_path, "rm", "-q", "praxis/code.py")
    commit(tmp_path)
    return tmp_path, tagged


def test_records_moved_unchanged_match_the_tag(archived: tuple[Path, str]) -> None:
    repo, tagged = archived
    assert check_archive(repo, TAG, tagged, REQUIRED) == 4
    with pytest.raises(SystemExit, match="final-account"):
        check_archive(repo, TAG, tagged, (*REQUIRED, "archive/v1/final-account.json"))


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("archive/v1/registry/trials.jsonl", "a\nmore\n"),  # even growing is a change
        ("archive/v1/README.md", "reworded\n"),
        ("archive/v1/extra.md", "new\n"),
        ("archive/v1/journal/live.jsonl", None),
    ],
)
def test_any_change_to_the_archive_fails(
    archived: tuple[Path, str], rel: str, text: str | None
) -> None:
    repo, tagged = archived
    if text is None:
        (repo / rel).unlink()
    else:
        put(repo, rel, text)
    commit(repo)
    with pytest.raises(SystemExit, match=rel):
        check_archive(repo, TAG, tagged, REQUIRED)


def test_a_moved_or_missing_tag_fails(archived: tuple[Path, str]) -> None:
    repo, tagged = archived
    git(repo, "tag", "-f", TAG, "HEAD")
    with pytest.raises(SystemExit, match="no longer points"):
        check_archive(repo, TAG, tagged, REQUIRED)
    git(repo, "tag", "-d", TAG)
    with pytest.raises(SystemExit, match="cannot find"):
        check_archive(repo, TAG, tagged, REQUIRED)


def test_a_record_may_grow_but_not_change_shrink_or_vanish(tmp_path: Path) -> None:
    rel = "journal/flow.jsonl"
    git(tmp_path, "init", "-q")
    put(tmp_path, "x", "x")
    before = commit(tmp_path)
    check_grows(tmp_path, rel, before)  # not started yet
    put(tmp_path, rel, "1\n2\n")
    check_grows(tmp_path, rel, before)  # its first lines
    old = commit(tmp_path)
    put(tmp_path, rel, "1\n2\n3\n")
    check_grows(tmp_path, rel, old)
    for bad in ("1\n", "1\nX\n3\n", "0\n1\n2\n"):
        put(tmp_path, rel, bad)
        with pytest.raises(SystemExit, match="append only"):
            check_grows(tmp_path, rel, old)
    (tmp_path / rel).unlink()
    with pytest.raises(SystemExit, match="append only"):
        check_grows(tmp_path, rel, old)
    with pytest.raises(SystemExit, match="cannot find"):
        check_grows(tmp_path, rel, "f" * 40)


@pytest.mark.parametrize("rel", ["registry/flow_trials.jsonl", "journal/flow.jsonl"])
def test_a_record_must_end_its_last_line_and_keep_lf_endings(tmp_path: Path, rel: str) -> None:
    git(tmp_path, "init", "-q")
    put(tmp_path, rel, "")
    empty = commit(tmp_path)
    for bad in (b"1\n2", b"1\r\n2\r\n"):
        (tmp_path / rel).write_bytes(bad)
        with pytest.raises(SystemExit, match="whole lines"):
            check_grows(tmp_path, rel, empty)
    (tmp_path / rel).unlink()  # even an empty record may not vanish
    with pytest.raises(SystemExit, match="append only"):
        check_grows(tmp_path, rel, empty)
