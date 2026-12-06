"""Offline controls for the credential set a confirmatory edition binds into its signed plan."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from evaluation.pilot.w5_confirmatory import chat_credentials, embedding_credentials

FILES = "W5_PROVIDER_TOKEN_FILES"
FILE = "W5_PROVIDER_TOKEN_FILE"
EMBEDDING_FILES = "W5_EMBEDDING_TOKEN_FILES"
EMBEDDING_FILE = "W5_EMBEDDING_TOKEN"


def _write(root: Path, name: str, value: str) -> Path:
    path = root / name
    path.write_text(value + "\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FILES, raising=False)
    monkeypatch.delenv(FILE, raising=False)
    monkeypatch.delenv(EMBEDDING_FILES, raising=False)
    monkeypatch.delenv(EMBEDDING_FILE, raising=False)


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


def test_embedding_credentials_rotate_on_their_own_list(tmp_path: Path) -> None:
    # The embedding provider meters a daily quota of its own, so it is loaded separately from the
    # chat keys and cannot be pointed at one of them by accident.
    first = _write(tmp_path, "e1.key", "emb-a")
    second = _write(tmp_path, "e2.key", "emb-b")
    third = _write(tmp_path, "e3.key", "emb-c")
    os.environ[EMBEDDING_FILES] = os.pathsep.join(str(path) for path in (first, second, third))
    assert embedding_credentials() == ("emb-a", "emb-b", "emb-c")


def test_a_single_embedding_file_is_still_one_credential(tmp_path: Path) -> None:
    os.environ[EMBEDDING_FILE] = str(_write(tmp_path, "e1.key", "emb-a"))
    assert embedding_credentials() == ("emb-a",)


def test_embedding_files_take_precedence_over_the_single_form(tmp_path: Path) -> None:
    os.environ[EMBEDDING_FILE] = str(_write(tmp_path, "old.key", "spent"))
    os.environ[EMBEDDING_FILES] = str(_write(tmp_path, "e1.key", "emb-a"))
    assert embedding_credentials() == ("emb-a",)


def test_a_repeated_embedding_credential_is_refused(tmp_path: Path) -> None:
    first = _write(tmp_path, "e1.key", "same")
    second = _write(tmp_path, "e2.key", "same")
    os.environ[EMBEDDING_FILES] = os.pathsep.join(str(path) for path in (first, second))
    with pytest.raises(ValueError, match="distinct_provider_credentials_required"):
        embedding_credentials()


def test_an_empty_embedding_list_is_refused() -> None:
    with pytest.raises(ValueError, match="provider_credential_required"):
        embedding_credentials()


# ---------------------------------------------------------------- cohort shards
def test_a_single_process_takes_the_whole_cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    from evaluation.pilot.w5_confirmatory import shard

    monkeypatch.delenv("W5_SHARD", raising=False)
    assert shard() == (0, 1)


def test_a_shard_is_a_positional_slice(monkeypatch: pytest.MonkeyPatch) -> None:
    from evaluation.pilot.w5_confirmatory import shard

    monkeypatch.setenv("W5_SHARD", "2/4")
    assert shard() == (2, 4)


@pytest.mark.parametrize("raw", ["4/4", "-1/2", "a/b", "1/17", "1", "0/0", "1/2/3", " 1/2"])
def test_an_impossible_shard_is_refused(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    from evaluation.pilot.w5_confirmatory import shard

    # A shard index equal to its count would publish nothing, and an unparsed value would silently
    # publish everything in one process while the launcher believed it had sharded the cohort.
    monkeypatch.setenv("W5_SHARD", raw)
    with pytest.raises(ValueError, match="invalid_w5_shard"):
        shard()


def test_every_scenario_falls_in_exactly_one_slice() -> None:
    shards = [(index, count) for count in (1, 3, 8) for index in range(count)]
    for _, count in shards:
        assignment: list[int | None] = [None] * 384
        for index, total in shards:
            if total != count:
                continue
            for position in range(384):
                if position % total == index:
                    assert assignment[position] is None, "a scenario was assigned twice"
                    assignment[position] = index
        assert all(entry is not None for entry in assignment), "a scenario was assigned to nothing"


# ---------------------------------------------------------------- trace scopes
def test_single_process_keeps_the_default_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from evaluation.pilot.w5_confirmatory import trace_tag

    monkeypatch.delenv("W5_TRACE_TAG", raising=False)
    monkeypatch.delenv("W5_SHARD", raising=False)
    assert trace_tag() == "1"


def test_shards_derive_distinct_scopes_without_a_manual_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two shards with one shared default scope means the second cannot publish at all.
    from evaluation.pilot.w5_confirmatory import trace_tag

    monkeypatch.delenv("W5_TRACE_TAG", raising=False)
    tags = set()
    for index in range(4):
        monkeypatch.setenv("W5_SHARD", f"{index}/4")
        tags.add(trace_tag())
    assert len(tags) == 4


def test_an_explicit_tag_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    from evaluation.pilot.w5_confirmatory import trace_tag

    monkeypatch.setenv("W5_SHARD", "3/4")
    monkeypatch.setenv("W5_TRACE_TAG", "1700")
    assert trace_tag() == "1700"
