"""Archive verification uses the frozen scorer and never dispatches an unfinished case."""

import base64
import gzip
import json
from pathlib import Path

import pytest

from evaluation.pilot.contextual_archive import pack, verify
from evaluation.pilot.contextual_dev import manifest
from evaluation.pilot.contextual_score import score
from evaluation.pilot.ergo_live import persist


def test_archive_retains_empty_grid_and_detects_tampering(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    persist(source / "manifest.json", manifest("fixture"))
    report = score(source)
    persist(source / "report.json", report)
    archive = tmp_path / "study.json.gz"
    pack(source, archive)
    assert verify(archive) == report
    with pytest.raises(FileExistsError):
        pack(source, archive)
    files = json.loads(gzip.decompress(archive.read_bytes()))
    files["report.json"] = base64.b64encode(b"{}").decode()
    archive.write_bytes(gzip.compress(json.dumps(files).encode()))
    with pytest.raises(ValueError, match="stored_report_does_not_reproduce"):
        verify(archive)
    files["../misc"] = ""
    archive.write_bytes(gzip.compress(json.dumps(files).encode()))
    with pytest.raises(ValueError, match="unexpected_study_input"):
        verify(archive)
