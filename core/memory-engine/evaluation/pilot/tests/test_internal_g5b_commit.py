"""Internal journal provenance controls using invented metadata and decisions."""

import gzip
import json
from pathlib import Path

import pytest

from evaluation.harness.config import canonical_json
from evaluation.pilot.internal_g5b import EDITION, commit, digest, write
from evaluation.pilot.w5_publisher import slot_id


@pytest.mark.parametrize(
    "mutation", [None, "arm", "edition", "package_sha256", "principal", "rows", "cell_principal", "filename"]
)
def test_commit_binds_each_cell_to_its_publisher_trace(tmp_path: Path, mutation: str | None) -> None:
    write(tmp_path / "manifest.json", {"fixture": True})
    package = digest((tmp_path / "manifest.json").read_bytes())
    user, noise, arm = "u000", "clean", "P-10"
    principal = "w5-" + digest(canonical_json([package, user, noise, arm]))
    rows = [None] * 68
    cell = dict(user=user, noise=noise, arm=arm, principal=principal, status="predicted", rows=68)
    cell["prediction_sha256"] = digest(canonical_json(rows))
    (tmp_path / "cells").mkdir()
    if mutation == "cell_principal":
        cell["principal"] = "other"
    filename = "other.json" if mutation == "filename" else f"{user}-{noise}-{arm}.json"
    write(tmp_path / "cells" / filename, cell)
    traces = tmp_path / "traces" / f"{package}-U"
    traces.mkdir(parents=True)
    trace: dict[str, object] = dict(
        edition=EDITION, package_sha256=package, suite="U", cluster=user, noise=noise, arm=arm
    )
    trace.update(principal=principal, rows=rows)
    if mutation in trace:
        trace[mutation] = [True] * 68 if mutation == "rows" else "different"
    write(traces / f"{principal}.json", trace)

    if mutation:
        with pytest.raises(ValueError, match="cell_(trace|digest)_mismatch"):
            commit(tmp_path)
        assert not (tmp_path / "commitment.json").exists()
        assert not (tmp_path / "predictions.json.gz").exists()
    else:
        commit(tmp_path)
        payload = gzip.decompress((tmp_path / "predictions.json.gz").read_bytes())
        marker = json.loads((tmp_path / "commitment.json").read_bytes())
        assert marker["sha256"] == digest(payload)
        assert json.loads(payload) == [
            dict(id=slot_id(EDITION, user, noise, arm, i), decision=None) for i in range(20, 88)
        ]
