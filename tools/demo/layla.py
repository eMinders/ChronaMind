"""Local, model-free Layla scenario for the disposable ChronaMind demo stack."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal
from urllib.parse import quote

import httpx
import jwt
from check import APP_URL, ENV_FILE, parse_env_file
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ENGINE_URL = "http://127.0.0.1:8100"
STUDIO_URL = "http://localhost:5173"
STATE_DIR = Path(__file__).resolve().parent / ".state"
EMAIL = "layla.demo@example.com"
FORMER_RESIDENCE = "I live in Alexandria"
HELD_CLAIM = "I might switch to a vegetarian diet"
FACTS = (
    (FORMER_RESIDENCE, "residence"),
    ("I moved to Cairo", "residence"),
    ("I work at Nile Analytics", "employer"),
    ("I prefer morning meetings", None),
    (HELD_CLAIM, None),
)
COUNT_FIELDS = (
    "deletion_epoch",
    "deleted_versions",
    "dependents",
    "rederived_dependents",
    "retired_dependents",
    "deleted_turns",
    "deleted_entities",
    "deleted_mentions",
)


class DemoError(Exception):
    """A local, printable failure message with no credentials or response bodies."""


class SeedState(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    generation: str = Field(
        default_factory=lambda: secrets.token_hex(16), pattern=r"^[a-f0-9]{32}$"
    )
    phase: Literal["registering", "seeding", "seeded", "resetting", "ready"]
    user_id: int | None = Field(default=None, gt=0)
    registration_key: str | None = None
    anchor_id: str | None = None
    held_id: str | None = None


@dataclass(frozen=True)
class Account:
    user_id: int
    token: str = dataclass_field(repr=False)


@contextmanager
def _lock(directory: Path) -> Iterator[None]:
    """An OS-backed lock shared by the two commands, also released on process exit."""
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "layla.lock", timeout=1.0)) as connection:
        try:
            connection.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise DemoError(
                "Layla demo state is busy or unavailable. Retry once the other command finishes."
            ) from None
        try:
            yield
        finally:
            connection.rollback()


def _save_private(path: Path, value: str) -> None:
    """Replace private state atomically so a retry cannot see a partially written generation."""
    with NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        except OSError:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.chmod(0o600)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _load_state(path: Path) -> SeedState | None:
    if not path.exists():
        return None
    try:
        return SeedState.model_validate_json(path.read_text(encoding="utf-8"))
    except (ValidationError, UnicodeError):
        raise DemoError(
            "The local Layla state is invalid. Restore the state or wipe and rebuild the disposable stack."
        ) from None


def _save_state(path: Path, state: SeedState) -> None:
    _save_private(path, state.model_dump_json())


def _object(response: httpx.Response, operation: str) -> dict[str, Any]:
    if response.status_code != 200:
        raise DemoError(f"{operation} failed (HTTP {response.status_code}).")
    try:
        body = response.json()
    except ValueError:
        raise DemoError(f"{operation} returned invalid data.") from None
    if not isinstance(body, dict):
        raise DemoError(f"{operation} returned invalid data.")
    return body


def _request(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    token: str | None = None,
    **kwargs: Any,
) -> httpx.Response:
    try:
        return client.request(
            method,
            url,
            headers={"Authorization": f"Bearer {token}"} if token else None,
            **kwargs,
        )
    except httpx.HTTPError:
        raise DemoError(
            "The local demo service did not answer. Check the stack and retry the same command."
        ) from None


def _account(
    body: dict[str, Any], signing_key: str, *, registration: bool = False
) -> Account:
    token_data = body.get("token") if registration else body
    token = token_data.get("access_token") if isinstance(token_data, dict) else None
    if not isinstance(token, str):
        raise DemoError("The demo app did not return a user token.")
    try:
        claims = jwt.decode(
            token,
            signing_key,
            algorithms=["HS256"],
            options={"require": ["sub", "exp", "iat"]},
        )
        subject = claims["sub"]
        if (
            not isinstance(subject, str)
            or not subject.isascii()
            or not subject.isdecimal()
        ):
            raise ValueError
        user_id = int(subject)
        if user_id <= 0 or str(user_id) != subject:
            raise ValueError
    except (jwt.PyJWTError, ValueError):
        raise DemoError(
            "The local demo app returned an unverifiable user identity."
        ) from None
    if registration and (body.get("id") != user_id or body.get("email") != EMAIL):
        raise DemoError("The registration does not match the requested demo account.")
    return Account(user_id, token)


def _authenticate(
    client: httpx.Client,
    signing_key: str,
    password: str,
    state: SeedState | None,
    state_path: Path,
    *,
    seed: bool,
    generated_password: bool,
) -> tuple[Account, SeedState | None]:
    registration_key = hmac.new(
        signing_key.encode(), password.encode(), hashlib.sha256
    ).hexdigest()
    registering = state is not None and state.phase == "registering"
    if (
        registering
        and state is not None
        and state.registration_key != registration_key
        and seed
    ):
        raise DemoError(
            "The pending registration used a different password. Retry with that password or run reset."
        )

    login = _request(
        client,
        "POST",
        f"{APP_URL}/api/v1/auth/login",
        data={"email": EMAIL, "password": password, "grant_type": "password"},
    )
    if login.status_code == 200:
        account = _account(_object(login, "Demo login"), signing_key)
        if seed and state is None:
            raise DemoError(
                "This Layla account has no local seed state. Run reset.py before seeding it."
            )
    elif login.status_code == 401 and seed and (state is None or registering):
        if state is None:
            state = SeedState(phase="registering", registration_key=registration_key)
            _save_state(state_path, state)
        registration = _request(
            client,
            "POST",
            f"{APP_URL}/api/v1/auth/register",
            json={"email": EMAIL, "username": "Layla", "password": password},
        )
        if registration.status_code in (400, 422):
            state_path.unlink(missing_ok=True)
        if registration.status_code == 400:
            raise DemoError(
                "Layla may already exist. Supply her current DEMO_SEED_PASSWORD and run reset.py."
            )
        account = _account(
            _object(registration, "Demo registration"), signing_key, registration=True
        )
    else:
        raise DemoError(
            f"Demo login failed (HTTP {login.status_code}). Check the Layla credentials."
        )

    if state is not None and state.user_id not in (None, account.user_id):
        raise DemoError(
            "The authenticated account does not match the local seed state."
        )
    if seed and state is not None and state.phase == "registering":
        state = SeedState(
            generation=state.generation, phase="seeding", user_id=account.user_id
        )
        _save_state(state_path, state)
        if generated_password:
            print(f"Generated Layla password: {password}")
    return account, state


def _detail(
    client: httpx.Client, account: Account, artifact_id: str
) -> dict[str, Any] | None:
    url = f"{APP_URL}/api/v1/memory/{quote(artifact_id, safe='')}"
    response = _request(client, "GET", url, token=account.token)
    if response.status_code == 404:
        try:
            body = response.json()
            detail = body.get("detail") if isinstance(body, dict) else None
        except ValueError:
            detail = None
        if isinstance(detail, dict) and detail.get("code") == "forbidden":
            return None
    item = _object(response, "Memory detail")
    if item.get("id") != artifact_id:
        raise DemoError("Memory detail returned an unexpected artifact ID.")
    return item


def _engine_write(
    client: httpx.Client,
    account: Account,
    token: str,
    operation: str,
    arguments: dict[str, Any],
) -> str:
    response = _request(
        client,
        "POST",
        f"{ENGINE_URL}/v1/call",
        token=token,
        json={
            "principal": str(account.user_id),
            "operation": operation,
            "arguments": arguments,
        },
    )
    result = _object(response, operation).get("result")
    artifact_id = result.get("id") if isinstance(result, dict) else None
    if not isinstance(artifact_id, str) or not artifact_id:
        raise DemoError(f"{operation} did not return an artifact receipt.")
    return artifact_id


def _check_anchor(client: httpx.Client, account: Account, anchor_id: str) -> None:
    anchor = _detail(client, account, anchor_id)
    if anchor is None or anchor.get("kind") != "episode":
        raise DemoError(
            "The seed generation is no longer readable. Run reset.py before reseeding."
        )


def _write_scenario(
    client: httpx.Client,
    account: Account,
    token: str,
    state: SeedState,
    state_path: Path,
) -> None:
    scope = f"/u/{account.user_id}/"
    for position, (content, slot) in enumerate(FACTS):
        turn = f"seed-layla-{state.generation}-{position}"
        source = {
            "type": "external",
            "ref": f"app://session/{turn}",
            "span": content[:64],
            "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "role": "user",
        }
        episode = _engine_write(
            client,
            account,
            token,
            "ingest_episode",
            {
                "scope": scope,
                "content": content,
                "source": source,
                "event_time": None,
                "idempotency_key": f"episode:{turn}",
            },
        )
        if position == 0:
            _check_anchor(client, account, episode)
            state.anchor_id = episode
            _save_state(state_path, state)
        arguments = {
            "scope": scope,
            "kind": "claim",
            "content": content,
            "evidence": [source],
            "event_range": None,
            "cardinality": "single" if slot else "multi",
            "idempotency_key": f"claim:{turn}",
        }
        if slot:
            arguments["semantic_slot"] = slot
        if content == HELD_CLAIM:
            arguments["assertion_mode"] = "hedged"
        claim = _engine_write(client, account, token, "assert", arguments)
        if content == HELD_CLAIM:
            state.held_id = claim
    _save_state(state_path, state)


def _contents(view: dict[str, Any], section: str) -> list[str]:
    items = view.get(section)
    if not isinstance(items, list):
        raise DemoError("The demo app returned an invalid memory view.")
    texts: list[str] = []
    for item in items:
        text = item.get("content") if isinstance(item, dict) else None
        if not isinstance(text, str):
            raise DemoError("The demo app returned an invalid memory item.")
        texts.append(text)
    return texts


def _seed(
    client: httpx.Client,
    account: Account,
    token: str,
    state: SeedState | None,
    state_path: Path,
) -> None:
    if state is None or state.phase == "resetting":
        raise DemoError("Finish reset.py before seeding.")
    if state.anchor_id:
        _check_anchor(client, account, state.anchor_id)
    needs_seed = state.phase != "seeded"
    if needs_seed:
        state.phase = "seeding"
        _save_state(state_path, state)
        _write_scenario(client, account, token, state, state_path)

    view = _object(
        _request(client, "GET", f"{APP_URL}/api/v1/memory/", token=account.token),
        "Current memory",
    )
    facts = _contents(view, "known_facts")
    conversation = _contents(view, "conversation")
    contents = set(facts)
    turns = set(conversation)
    expected = {text for text, _ in FACTS[1:-1]}
    expected_turns = {text for text, _ in FACTS}
    if (
        not expected.issubset(contents)
        or FORMER_RESIDENCE in contents
        or not expected_turns.issubset(turns)
    ):
        raise DemoError(
            "Layla's seeded facts and conversation do not match the demo scenario. Run reset.py to start over."
        )
    held_id = state.held_id
    if not held_id:
        raise DemoError(
            "The seed state has no held claim receipt. Run reset.py to start over."
        )
    held = _detail(client, account, held_id)
    if held is not None and (held.get("kind"), held.get("content")) != (
        "claim",
        HELD_CLAIM,
    ):
        raise DemoError(
            "The held claim receipt does not match Layla's demo claim. Retry seed.py."
        )
    pending = held is not None and held.get("lifecycle") == "contested"
    if needs_seed:
        if not pending:
            raise DemoError(
                "The seeded claim could not be verified as contested. Check it or retry seed.py."
            )
        state.phase = "seeded"
        _save_state(state_path, state)
    print(
        f"Layla is ready with {len(facts)} known facts and {len(conversation)} conversation entries."
    )
    if pending:
        print(f"Pending claim: {STUDIO_URL}/memory/{quote(held_id, safe='')}")
    else:
        if held is None:
            print("The demo claim is no longer readable.")
        elif held.get("lifecycle") == "asserted":
            print("The demo claim is now an asserted fact.")
        else:
            print("The demo claim is readable and no longer contested.")
        print("Reset and seed to show the pending claim again.")


def _reset(
    client: httpx.Client, account: Account, state: SeedState | None, state_path: Path
) -> None:
    if state is None:
        state = SeedState(phase="resetting", user_id=account.user_id)
    state.phase = "resetting"
    state.user_id = account.user_id
    state.registration_key = None
    _save_state(state_path, state)
    response = _request(
        client,
        "POST",
        f"{APP_URL}/api/v1/memory/forget",
        token=account.token,
        json={"confirm": "DELETE"},
    )
    result = _object(response, "Demo reset")
    counts, checks = result.get("receipt"), result.get("checks")
    if not isinstance(counts, dict) or not isinstance(checks, dict):
        raise DemoError(
            "Forget returned an invalid receipt. Retry reset.py to verify erasure."
        )
    for field in COUNT_FIELDS:
        value = counts.get(field)
        if type(value) is not int or value < 0:
            raise DemoError("Forget returned invalid deletion counts. Retry reset.py.")
        print(f"{field}: {value}")
    for field in ("cleared_chat_sessions", "failed_chat_sessions"):
        value = result.get(field)
        if type(value) is not int or value < 0:
            raise DemoError(
                "Forget returned invalid chat session counts. Retry reset.py."
            )
        print(f"{field}: {value}")

    chat = checks.get("chat_history_cleared")
    empty = checks.get("memory_list_empty")
    exported = checks.get("export_artifact_count")
    old = checks.get("old_item_not_found")
    if (
        type(chat) is not bool
        or (empty is not None and type(empty) is not bool)
        or (exported is not None and (type(exported) is not int or exported < 0))
        or (old is not None and type(old) is not bool)
        or not {
            "chat_history_cleared",
            "memory_list_empty",
            "export_artifact_count",
            "old_item_not_found",
        }
        <= checks.keys()
    ):
        raise DemoError("Forget returned invalid verification checks. Retry reset.py.")
    print(f"chat_history_cleared: {chat}")
    print(f"memory_list_empty: {empty if empty is not None else 'unverified'}")
    print(
        f"export_artifact_count: {exported if exported is not None else 'unverified'}"
    )
    print(f"old_item_not_found: {old if old is not None else 'no result'}")

    if (
        chat is not True
        or empty is not True
        or exported != 0
        or old is False
        or result["failed_chat_sessions"] != 0
    ):
        raise DemoError("Reset is incomplete. Retry reset.py before seeding.")
    previous_ids = [
        artifact_id for artifact_id in (state.anchor_id, state.held_id) if artifact_id
    ]
    for artifact_id in previous_ids:
        if _detail(client, account, artifact_id) is not None:
            raise DemoError(
                "A pre-reset demo artifact is still readable. Retry reset.py before seeding."
            )
    if previous_ids:
        print("Verified the prior demo IDs are no longer readable.")
    elif old is None:
        print("No prior demo ID was recorded locally.")
    _save_state(state_path, SeedState(phase="ready", user_id=account.user_id))
    print("Layla was reset. Run seed.py to start a fresh demo generation.")


def run(
    action: Literal["seed", "reset"],
    *,
    env_file: Path = ENV_FILE,
    state_dir: Path = STATE_DIR,
    password: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> int:
    """Run one operation against the local stack, returning a CLI exit code."""
    try:
        if not env_file.is_file():
            raise DemoError(
                "Start the local stack with uv run --project apps/api python tools/demo/up.py."
            )
        values = parse_env_file(env_file)
        token = values.get("MEMORY_ENGINE_TOKEN")
        signing_key = values.get("JWT_SECRET_KEY")
        if (
            not token
            or not signing_key
            or values.get("MEMORY_ENGINE_URL", "").rstrip("/") != ENGINE_URL
        ):
            raise DemoError(
                "The local demo needs its generated loopback writer credentials. Re-run up.py."
            )
        if values.get("JWT_ALGORITHM", "HS256") != "HS256":
            raise DemoError(
                "The demo account tools require the demo app's HS256 token signer."
            )
        with (
            _lock(state_dir),
            httpx.Client(
                transport=transport,
                trust_env=False,
                follow_redirects=False,
                timeout=45,
            ) as client,
        ):
            state_path = state_dir / "layla.json"
            local_password = state_dir / "layla-password"
            state = _load_state(state_path)
            if action == "seed" and state is not None and state.phase == "resetting":
                raise DemoError("Finish reset.py before seeding.")
            generated_password = not bool(password)
            if not password:
                if local_password.is_file():
                    password = local_password.read_text(encoding="utf-8").strip()
                elif action == "seed" and (
                    state is None or state.phase == "registering"
                ):
                    password = f"Demo-{secrets.token_urlsafe(18)}!A1"
                    _save_private(local_password, password)
                else:
                    raise DemoError(
                        "Provide DEMO_SEED_PASSWORD for the existing Layla account."
                    )
            if not password:
                raise DemoError(
                    "The saved demo password is empty. Provide DEMO_SEED_PASSWORD."
                )
            account, state = _authenticate(
                client,
                signing_key,
                password,
                state,
                state_path,
                seed=action == "seed",
                generated_password=generated_password,
            )
            if action == "seed":
                _seed(client, account, token, state, state_path)
            else:
                _reset(client, account, state, state_path)
    except DemoError as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error):
        print(
            "FAIL: Could not read or save the local Layla demo state.", file=sys.stderr
        )
        return 1
    return 0
