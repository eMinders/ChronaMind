"""Pack and verify the exact frozen contextual scorer inputs without network or database access."""

import argparse
import base64
import binascii
import gzip
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluation.pilot.contextual_score import ARMS, cases, digest, score


def _allowed(name: str) -> bool:
    if name in {"manifest.json", "report.json"}:
        return True
    return any(
        name == f"{stream}-{arm}.json" or re.fullmatch(rf"call-[0-9]{{3}}-{arm}-{stream}-[1-5]\.json", name)
        for stream in cases()
        for arm in ARMS
    )


def pack(source: Path, destination: Path) -> None:
    expected = score(source)
    if expected != json.loads((source / "report.json").read_bytes()):
        raise ValueError("stored_report_does_not_reproduce")
    files = {}
    for name in (*expected["artifact_sha256"], "report.json"):
        path = source / name
        if not _allowed(name) or path.is_symlink():
            raise ValueError("unexpected_study_input")
        data = path.read_bytes()
        if name != "report.json" and digest(data) != expected["artifact_sha256"][name]:
            raise ValueError("source_changed_while_packing")
        files[name] = base64.b64encode(data).decode("ascii")
    payload = gzip.compress(json.dumps(files, sort_keys=True, separators=(",", ":")).encode(), mtime=0)
    with destination.open("xb") as output:
        output.write(payload)


def verify(archive: Path) -> dict:
    with gzip.open(archive, "rb") as handle:
        raw = handle.read(20_000_001)
    if len(raw) > 20_000_000:
        raise ValueError("study_archive_too_large")
    files = json.loads(raw)
    if not isinstance(files, dict) or not all(_allowed(k) for k in files):
        raise ValueError("unexpected_study_input")
    with TemporaryDirectory() as temp:
        directory = Path(temp)
        for name, encoded in files.items():
            if not isinstance(encoded, str):
                raise ValueError("invalid_study_bytes")
            try:
                data = base64.b64decode(encoded, validate=True)
            except binascii.Error:
                raise ValueError("invalid_study_bytes") from None
            (directory / name).write_bytes(data)
        result = score(directory)
        if set(files) != {*result["artifact_sha256"], "report.json"} or result != json.loads(
            (directory / "report.json").read_bytes()
        ):
            raise ValueError("stored_report_does_not_reproduce")
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--pack", metavar="STUDY_DIRECTORY", type=Path)
    args = parser.parse_args()
    if args.pack:
        pack(args.pack, args.archive)
    print(json.dumps(verify(args.archive), ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
