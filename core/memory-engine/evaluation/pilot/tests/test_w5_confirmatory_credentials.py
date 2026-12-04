"""Offline controls for the credential set a confirmatory edition binds into its signed plan."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from evaluation.pilot.w5_confirmatory import chat_credentials

FILES = "W5_PROVIDER_TOKEN_FILES"
FILE = "W5_PROVIDER_TOKEN_FILE"


def _write(root: Path, name: str, value: str) -> Path:
    path = root / name
    path.write_text(value + "\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FILES, raising=False)
    monkeypatch.delenv(FILE, raising=False)


def test_every_listed_file_is_loaded_in_order(tmp_path: Path) -> None:
    first = _write(tmp_path, "one.key", "key-a")
    second = _write(tmp_path, "two.key", "key-b")
    third = _write(tmp_path, "three.key", "key-c")
    os.environ[FILES] = os.pathsep.join(str(path) for path in (first, second, third))
    # Trailing whitespace in a credential file is ordinary; the loader strips it and nothing else.
    assert chat_credentials() == ("key-a", "key-b", "key-c")


def test_single_file_form_still_describes_one_credential(tmp_path: Path) -> None:
    os.environ[FILE] = str(_write(tmp_path, "one.key", "key-a"))
    assert chat_credentials() == ("key-a",)


def test_the_listed_files_take_precedence_when_both_forms_are_set(tmp_path: Path) -> None:
    os.environ[FILE] = str(_write(tmp_path, "old.key", "stale"))
    os.environ[FILES] = str(_write(tmp_path, "one.key", "key-a"))
    assert chat_credentials() == ("key-a",)


def test_a_repeated_credential_is_refused(tmp_path: Path) -> None:
    first = _write(tmp_path, "one.key", "same")
    second = _write(tmp_path, "two.key", "same")
    os.environ[FILES] = os.pathsep.join(str(path) for path in (first, second))
    # Two paths to one key would silently halve the throughput the plan was sized for.
    with pytest.raises(ValueError, match="distinct_provider_credentials_required"):
        chat_credentials()


def test_an_empty_credential_file_is_refused(tmp_path: Path) -> None:
    os.environ[FILES] = str(_write(tmp_path, "one.key", ""))
    with pytest.raises(ValueError, match="provider_credential_required"):
        chat_credentials()


def test_no_credential_at_all_is_refused() -> None:
    with pytest.raises(ValueError, match="provider_credential_required"):
        chat_credentials()
