"""Public API contract tests for the Layla demo commands."""

from __future__ import annotations

import hashlib
import importlib
import json
import runpy
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, Literal
from urllib.parse import parse_qs
from uuid import NAMESPACE_URL, uuid5

import httpx
import jwt
import pytest

DEMO_DIR = Path(__file__).resolve().parents[3] / "tools" / "demo"
EMAIL = "layla.demo@example.com"
OWNER = 23
JWT_KEY = "unit-test-signing-key-only-for-synthetic-layla-demo"
INSPECTOR_TOKEN = "synthetic-layla-inspector-token"
AGENT_TOKEN = "synthetic-layla-agent-token"
DATABASE_PASSWORD = "synthetic-postgres-password"
PASSWORD = "LaylaDemoValid#9a"


def _token(principal: int) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {"sub": str(principal), "iat": now, "exp": now + timedelta(minutes=10)}, JWT_KEY, algorithm="HS256"
    )


@dataclass
class _Demo:
    """Exercise the scripts against synthetic responses matching the public HTTP contracts."""

    password: str | None = None
    principal: int = OWNER
    artifacts: dict[str, dict[str, Any]] = field(default_factory=dict)
    writes: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    receipts: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)
    issued_tokens: set[str] = field(default_factory=set)
    forget_attempts: int = 0
    partial_reset_once: bool = False
    retained_held_on_reset: bool = False
    lose_assert_responses: bool = False
    reject_registration: bool = False
    lose_registration_response: bool = False
    lose_forget_response: bool = False
    held_detail_override: dict[str, str] = field(default_factory=dict)

    @property
    def held_id(self) -> str:
        """Return the only staged claim ID."""
        (held,) = (item["id"] for item in self.artifacts.values() if item["lifecycle"] == "contested")
        return held

    @property
    def known_facts(self) -> list[dict[str, Any]]:
        """Return the facts visible after applying exclusive slot semantics."""
        return [item for item in self.artifacts.values() if item["lifecycle"] == "asserted"]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Dispatch a request to the isolated fake for its exact origin and path."""
        assert request.url.scheme == "http"
        assert request.url.host == "127.0.0.1"
        if request.url.port == 8100:
            return self._engine(request)
        assert request.url.port == 8000
        if request.url.path in {"/api/v1/auth/login", "/api/v1/auth/register"}:
            return self._auth(request)
        token = request.headers["Authorization"].removeprefix("Bearer ")
        assert token in self.issued_tokens
        assert jwt.decode(token, JWT_KEY, algorithms=["HS256"])["sub"] == str(OWNER)
        if request.url.path == "/api/v1/memory/forget":
            return self._forget(request)
        assert request.method == "GET"
        if request.url.path.rstrip("/") == "/api/v1/memory":
            return httpx.Response(
                200,
                json={
                    "known_facts": self.known_facts,
                    "hypotheses": [],
                    "procedures": [],
                    "conflicts": [],
                    "conversation": [item for item in self.artifacts.values() if item["kind"] == "episode"],
                },
            )
        assert request.url.path.startswith("/api/v1/memory/")
        item = self.artifacts.get(request.url.path.rsplit("/", 1)[1])
        if item is None:
            return httpx.Response(404, json={"detail": {"code": "forbidden", "detail": "Item unavailable."}})
        if item["lifecycle"] == "contested":
            item = {**item, **self.held_detail_override}
        return httpx.Response(200, json=item)

    def _auth(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        access_token = _token(self.principal)
        if request.url.path.endswith("/register"):
            body = json.loads(request.content)
            assert body["email"] == EMAIL
            if self.reject_registration:
                return httpx.Response(
                    422,
                    json={"detail": f"Rejected {body['password']} with {INSPECTOR_TOKEN} and {DATABASE_PASSWORD}"},
                )
            if self.password is not None:
                return httpx.Response(400, json={"detail": "Email already registered"})
            self.password = body["password"]
            if self.lose_registration_response:
                raise httpx.ReadTimeout("Synthetic registration response lost after commit", request=request)
            self.issued_tokens.add(access_token)
            return httpx.Response(200, json={"id": OWNER, "email": EMAIL, "token": {"access_token": access_token}})
        body = parse_qs(request.content.decode())
        assert body["grant_type"] == ["password"]
        assert body["email"] == [EMAIL]
        if body["password"] != [self.password]:
            return httpx.Response(401, json={"detail": "Incorrect email or password"})
        self.issued_tokens.add(access_token)
        return httpx.Response(200, json={"access_token": access_token})

    def _engine(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/v1/call"
        assert request.headers["Authorization"] == f"Bearer {AGENT_TOKEN}"
        body = json.loads(request.content)
        assert body["principal"] == str(OWNER)
        operation, arguments = body["operation"], body["arguments"]
        assert arguments["scope"] == f"/u/{OWNER}/"
        assert operation in {"ingest_episode", "assert"}
        key = arguments["idempotency_key"]
        self.writes.append((operation, key, arguments))
        replay_key = (operation, key)
        if replay_key not in self.receipts:
            self.receipts[replay_key] = self._store(operation, key, arguments)
        if operation == "assert" and self.lose_assert_responses:
            raise httpx.ReadTimeout("Synthetic response lost after commit", request=request)
        return httpx.Response(200, json={"result": self.receipts[replay_key]})

    def _store(self, operation: str, key: str, arguments: dict[str, Any]) -> dict[str, str]:
        item_id = str(uuid5(NAMESPACE_URL, f"test-layla-{operation}-{key}"))
        content = arguments["content"]
        assert isinstance(content, str) and content
        digest = hashlib.sha256(content.encode()).hexdigest()
        if operation == "ingest_episode":
            kind, lifecycle = "episode", "observed"
            source = arguments["source"]
        else:
            kind = "claim"
            lifecycle = "contested" if arguments.get("assertion_mode") == "hedged" else "asserted"
            (source,) = arguments["evidence"]
            if arguments["cardinality"] == "single":
                for previous in self.known_facts:
                    if previous["semantic_slot"] == arguments["semantic_slot"]:
                        previous["lifecycle"] = "retired"
        assert source["role"] == "user" and source["content_hash"] == digest
        self.artifacts[item_id] = {
            "id": item_id,
            "kind": kind,
            "content": content,
            "channel": "conflicts" if lifecycle == "contested" else "facts",
            "lifecycle": lifecycle,
            "semantic_slot": arguments.get("semantic_slot"),
            "verification": "unverified",
            "sources": [],
        }
        return {"id": item_id, "effect": lifecycle, "recorded_at": datetime.now(UTC).isoformat()}

    def _forget(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert json.loads(request.content) == {"confirm": "DELETE"}
        self.forget_attempts += 1
        erased = len(self.artifacts)
        retained = [item for item in self.artifacts.values() if item["lifecycle"] == "contested"]
        self.artifacts.clear()
        if self.retained_held_on_reset:
            self.artifacts.update((item["id"], item) for item in retained)
        if self.lose_forget_response:
            raise httpx.ReadTimeout("synthetic response loss after Forget committed", request=request)
        partial = self.partial_reset_once and self.forget_attempts == 1
        return httpx.Response(
            200,
            json={
                "receipt": {
                    "deletion_epoch": self.forget_attempts,
                    "deleted_versions": erased,
                    "dependents": 0,
                    "rederived_dependents": 0,
                    "retired_dependents": 0,
                    "deleted_turns": 0,
                    "deleted_entities": 0,
                    "deleted_mentions": 0,
                },
                "cleared_chat_sessions": int(not partial),
                "failed_chat_sessions": int(partial),
                "checks": {
                    "chat_history_cleared": not partial,
                    "memory_list_empty": True,
                    "export_artifact_count": 0,
                    "old_item_not_found": True if erased else None,
                },
            },
        )


@pytest.fixture
def layla(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(DEMO_DIR))
    monkeypatch.delenv("DEMO_SEED_PASSWORD", raising=False)
    return importlib.import_module("layla")


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    env_file = tmp_path / ".env.demo"
    env_file.write_text(
        f"JWT_SECRET_KEY={JWT_KEY}\nMEMORY_ENGINE_URL=http://127.0.0.1:8100\n"
        f"MEMORY_ENGINE_USER_TOKEN={INSPECTOR_TOKEN}\nMEMORY_ENGINE_TOKEN={AGENT_TOKEN}\n"
        f"POSTGRES_PASSWORD={DATABASE_PASSWORD}\n",
        encoding="utf-8",
    )
    return env_file


def _run(
    layla: ModuleType, env_file: Path, demo: _Demo, action: Literal["seed", "reset"], password: str | None = PASSWORD
) -> int:
    return layla.run(
        action,
        env_file=env_file,
        state_dir=env_file.parent / ".state",
        password=password,
        transport=httpx.MockTransport(demo),
    )


def _assert_output_omits_secrets(captured: pytest.CaptureResult[str], *extra: str) -> None:
    output = captured.out + captured.err
    for secret in (JWT_KEY, INSPECTOR_TOKEN, AGENT_TOKEN, DATABASE_PASSWORD, PASSWORD, *extra):
        assert secret not in output


def test_seed_replays_same_demo_and_held_link(
    layla: ModuleType, env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo = _Demo()
    assert _run(layla, env_file, demo, "seed") == 0
    first = capsys.readouterr()
    held = demo.held_id
    assert f"/memory/{held}" in first.out
    assert len(demo.known_facts) >= 3
    assert any("Cairo" in fact["content"] for fact in demo.known_facts)
    assert all("Alexandria" not in fact["content"] for fact in demo.known_facts)
    assert any(item["kind"] == "episode" and "Alexandria" in item["content"] for item in demo.artifacts.values())
    first_ids = set(demo.artifacts)
    first_keys = set(demo.receipts)

    assert _run(layla, env_file, demo, "seed") == 0
    second = capsys.readouterr()
    assert f"/memory/{held}" in second.out
    assert set(demo.artifacts) == first_ids
    assert set(demo.receipts) == first_keys
    _assert_output_omits_secrets(first, *demo.issued_tokens)
    _assert_output_omits_secrets(second, *demo.issued_tokens)


def test_generated_password_is_printed_only_for_new_registration(
    layla: ModuleType, env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo = _Demo()
    assert _run(layla, env_file, demo, "seed", password=None) == 0
    first = capsys.readouterr()
    assert demo.password and first.out.count(demo.password) == 1
    _assert_output_omits_secrets(first, *demo.issued_tokens)

    assert _run(layla, env_file, demo, "seed", password=None) == 0
    _assert_output_omits_secrets(capsys.readouterr(), demo.password, *demo.issued_tokens)


def test_registration_refusal_does_not_echo_credentials(
    layla: ModuleType, env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo = _Demo(reject_registration=True)
    assert _run(layla, env_file, demo, "seed") != 0
    assert not demo.writes
    _assert_output_omits_secrets(capsys.readouterr())


def test_lost_registration_can_resume_without_creating_a_second_account(
    layla: ModuleType, env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo = _Demo(lose_registration_response=True)
    assert _run(layla, env_file, demo, "seed", password=None) != 0
    assert demo.password and not demo.writes
    _assert_output_omits_secrets(capsys.readouterr(), demo.password)

    assert _run(layla, env_file, demo, "seed", password=None) == 0
    captured = capsys.readouterr()
    assert captured.out.count(demo.password) == 1
    assert f"/memory/{demo.held_id}" in captured.out


def test_configured_password_is_used_without_printing_it(
    layla: ModuleType, env_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    demo = _Demo()
    monkeypatch.setenv("DEMO_SEED_PASSWORD", PASSWORD)
    run = layla.run

    def run_demo(action: Literal["seed", "reset"], *, password: str | None = None) -> int:
        return run(
            action,
            env_file=env_file,
            state_dir=env_file.parent / ".state",
            password=password,
            transport=httpx.MockTransport(demo),
        )

    monkeypatch.setattr(layla, "run", run_demo)
    with pytest.raises(SystemExit) as seeded:
        runpy.run_path(str(DEMO_DIR / "seed.py"), run_name="__main__")
    assert seeded.value.code == 0
    assert demo.password == PASSWORD
    _assert_output_omits_secrets(capsys.readouterr(), *demo.issued_tokens)
    with pytest.raises(SystemExit) as reset:
        runpy.run_path(str(DEMO_DIR / "reset.py"), run_name="__main__")
    assert reset.value.code == 0
    assert demo.forget_attempts == 1
    _assert_output_omits_secrets(capsys.readouterr(), *demo.issued_tokens)


def test_partial_reset_cannot_reseed_until_retry_passes(
    layla: ModuleType, env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo = _Demo(partial_reset_once=True)
    assert _run(layla, env_file, demo, "seed") == 0
    capsys.readouterr()
    first_link = demo.held_id
    first_count = len(demo.known_facts)
    first_writes = len(demo.writes)

    assert _run(layla, env_file, demo, "reset") != 0
    _assert_output_omits_secrets(capsys.readouterr(), *demo.issued_tokens)
    assert not demo.artifacts
    assert _run(layla, env_file, demo, "seed") != 0
    assert len(demo.writes) == first_writes

    assert _run(layla, env_file, demo, "reset") == 0
    reset_output = capsys.readouterr()
    for name in ("chat_history_cleared", "memory_list_empty", "export_artifact_count", "old_item_not_found"):
        assert name in reset_output.out
    assert demo.forget_attempts == 2
    assert _run(layla, env_file, demo, "seed") == 0
    assert len(demo.known_facts) == first_count
    assert demo.held_id != first_link
    assert first_link not in demo.artifacts


def test_uncertain_write_resumes_the_same_generation(layla: ModuleType, env_file: Path) -> None:
    demo = _Demo(lose_assert_responses=True)
    assert _run(layla, env_file, demo, "seed") != 0
    acknowledged_by_engine = set(demo.receipts)
    first_ids = set(demo.artifacts)
    assert any(operation == "assert" for operation, _ in acknowledged_by_engine)
    demo.lose_assert_responses = False

    assert _run(layla, env_file, demo, "seed") == 0
    assert set(demo.receipts).issuperset(acknowledged_by_engine)
    assert set(demo.artifacts).issuperset(first_ids)
    assert len(demo.receipts) == 10
    assert len({item["content"] for item in demo.known_facts}) == len(demo.known_facts)


def test_reset_requires_prior_held_id_to_be_unreadable(layla: ModuleType, env_file: Path) -> None:
    demo = _Demo(retained_held_on_reset=True)
    assert _run(layla, env_file, demo, "seed") == 0
    held = demo.held_id
    assert _run(layla, env_file, demo, "reset") != 0
    assert held in demo.artifacts
    demo.retained_held_on_reset = False
    assert _run(layla, env_file, demo, "reset") == 0
    assert held not in demo.artifacts


@pytest.mark.parametrize("decision", ["confirm", "deny"])
def test_reseeding_does_not_reopen_a_user_decision(
    layla: ModuleType,
    env_file: Path,
    capsys: pytest.CaptureFixture[str],
    decision: Literal["confirm", "deny"],
) -> None:
    demo = _Demo()
    assert _run(layla, env_file, demo, "seed") == 0
    capsys.readouterr()
    held = demo.held_id
    write_count = len(demo.writes)
    if decision == "confirm":
        demo.artifacts[held]["lifecycle"] = "asserted"
        demo.artifacts[held]["channel"] = "facts"
    else:
        del demo.artifacts[held]
    assert _run(layla, env_file, demo, "seed") == 0
    output = capsys.readouterr().out
    assert f"/memory/{held}" not in output
    assert ("asserted fact" if decision == "confirm" else "no longer readable") in output
    assert len(demo.writes) == write_count


def test_authentication_as_different_principal_cannot_write_or_erase(layla: ModuleType, env_file: Path) -> None:
    demo = _Demo()
    assert _run(layla, env_file, demo, "seed") == 0
    first_writes = len(demo.writes)
    artifact_ids = set(demo.artifacts)
    demo.principal = 41

    assert _run(layla, env_file, demo, "seed") != 0
    assert _run(layla, env_file, demo, "reset") != 0
    assert len(demo.writes) == first_writes
    assert demo.forget_attempts == 0
    assert set(demo.artifacts) == artifact_ids


def test_preexisting_account_needs_reset_before_first_seed(layla: ModuleType, env_file: Path) -> None:
    demo = _Demo(password=PASSWORD)
    assert _run(layla, env_file, demo, "seed") != 0
    assert not demo.writes
    assert _run(layla, env_file, demo, "reset") == 0
    assert _run(layla, env_file, demo, "seed") == 0
    assert demo.forget_attempts == 1


def test_externally_forgotten_seed_is_not_recreated(layla: ModuleType, env_file: Path) -> None:
    demo = _Demo()
    assert _run(layla, env_file, demo, "seed") == 0
    write_count = len(demo.writes)
    demo.artifacts.clear()

    assert _run(layla, env_file, demo, "seed") != 0
    assert len(demo.writes) == write_count
    assert not demo.artifacts


def test_uncertain_forget_preserves_the_reset_fence(layla: ModuleType, env_file: Path) -> None:
    demo = _Demo()
    assert _run(layla, env_file, demo, "seed") == 0
    erased_id = demo.held_id
    previous_writes = len(demo.writes)

    demo.lose_forget_response = True
    assert _run(layla, env_file, demo, "reset") != 0
    assert not demo.artifacts
    assert _run(layla, env_file, demo, "seed") != 0
    assert len(demo.writes) == previous_writes

    demo.lose_forget_response = False
    assert _run(layla, env_file, demo, "reset") == 0
    assert _run(layla, env_file, demo, "seed") == 0
    assert demo.held_id != erased_id


def test_a_second_command_cannot_write_while_the_demo_lock_is_held(
    layla: ModuleType, env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo = _Demo()
    directory = env_file.parent / ".state"
    directory.mkdir()
    with closing(sqlite3.connect(directory / "layla.lock")) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        assert _run(layla, env_file, demo, "seed") != 0
        assert "busy" in capsys.readouterr().err
        assert demo.password is None
        assert not demo.writes
    assert _run(layla, env_file, demo, "seed") == 0


@pytest.mark.parametrize("override", [{"content": "Unexpected content"}, {"lifecycle": "asserted"}])
def test_first_seed_requires_an_authorized_matching_held_claim(
    layla: ModuleType, env_file: Path, capsys: pytest.CaptureFixture[str], override: dict[str, str]
) -> None:
    demo = _Demo(held_detail_override=override)
    assert _run(layla, env_file, demo, "seed") != 0
    assert "Pending claim:" not in capsys.readouterr().out
    original_keys = set(demo.receipts)
    original_writes = len(demo.writes)

    demo.held_detail_override = {}
    assert _run(layla, env_file, demo, "seed") == 0
    assert "Pending claim:" in capsys.readouterr().out
    assert len(demo.writes) > original_writes
    assert set(demo.receipts) == original_keys


def test_registration_validation_allows_a_corrected_password(layla: ModuleType, env_file: Path) -> None:
    demo = _Demo(reject_registration=True)
    assert _run(layla, env_file, demo, "seed", "InvalidOnce") != 0
    assert demo.password is None
    demo.reject_registration = False
    assert _run(layla, env_file, demo, "seed", PASSWORD) == 0
    assert demo.password == PASSWORD
