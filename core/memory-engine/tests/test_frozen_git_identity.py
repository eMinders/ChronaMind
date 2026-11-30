"""Exercise pre-W5 object identity checks in a synthetic repository with no blobs."""

import subprocess
from pathlib import Path

import pytest

from scripts.check_frozen_git_identity import BENCHMARKS, check_identity


@pytest.mark.parametrize("change", ["unrelated", "replace", "remove", "add", "mode", "manifest"])
def test_committed_identity_requires_only_trees(tmp_path: Path, change: str) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "--quiet", "--template=")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "synthetic fixture")
    git("config", "commit.gpgsign", "false")
    git("config", "core.hooksPath", "/dev/null")
    splits = tmp_path / BENCHMARKS / "splits"
    splits.mkdir(parents=True)
    split = splits / "own_P.yaml"
    split.write_text("synthetic split")
    (splits / "FREEZE_LIST.md").write_text("synthetic index")
    manifest = splits.parent / "own_P" / "MANIFEST.txt"
    manifest.parent.mkdir()
    manifest.write_text("synthetic manifest")
    git("add", ".")
    git("commit", "-qm", "fixture")
    baseline = git("rev-parse", "HEAD")
    if change == "unrelated":
        (splits / "helper.py").write_text("# synthetic source")
    elif change == "replace":
        split.write_text("changed split")
    elif change == "remove":
        split.unlink()
    elif change == "add":
        (splits / "additional.yaml").write_text("additional split")
    elif change == "mode":
        git("update-index", "--chmod=+x", str(split))
    elif change == "manifest":
        manifest.write_text("changed manifest")
    if change != "mode":
        git("add", "-A")
    git("commit", "-qm", "change")

    # Remove every synthetic worktree file and blob from both revisions. Any content read must fail.
    for path in splits.parent.rglob("*"):
        if path.is_file():
            path.unlink()
    records = git("rev-list", "--objects", "--all").splitlines()
    blobs = [row.split()[0] for row in records if git("cat-file", "-t", row.split()[0]) == "blob"]
    assert blobs
    for oid in blobs:
        (tmp_path / ".git/objects" / oid[:2] / oid[2:]).unlink()
    assert check_identity(tmp_path, baseline) == (change == "unrelated")
