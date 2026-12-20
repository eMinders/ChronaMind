"""Wire-protocol version negotiation and deprecation signaling (``V2-D17``).

The header rules are pure functions and settings defaults, so they are pinned here without a database or a socket;
the end-to-end host test in ``tests/integration/test_host_e2e_db.py`` proves they reach real HTTP responses.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from custom_memory_engine.api.entry import Credential, EntryError
from custom_memory_engine.host import HostCredentials, HostService, HostSettings, create_app
from custom_memory_engine.host.service import (
    API_DEPRECATION_ENV,
    API_SUNSET_ENV,
    API_VERSION,
    API_VERSION_HEADER,
    DEPRECATION_HEADER,
    MIN_DEPRECATION_WINDOW,
    SUNSET_HEADER,
    SUPPORTED_API_VERSIONS,
    negotiate_api_version,
    settings_from_environment,
)

TOKEN = "test-token-host-versioning"  # pragma: allowlist secret
BASE_ENV = {
    "CME_DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/db",
    "CME_RUNTIME_ROLE": "cme_rt",
    "CME_PROVENANCE_KEY": "p" * 32,
    "CME_DELETION_RECEIPT_KEY": "d" * 32,
}


def settings(**overrides: object) -> HostSettings:
    return HostSettings(
        dsn="postgresql://user:pass@127.0.0.1:5432/db",
        role="cme_rt",
        provenance_key=b"p" * 32,
        deletion_key=b"d" * 32,
        **overrides,  # type: ignore[arg-type]
    )


def test_the_current_major_version_is_supported_and_negotiated_when_absent() -> None:
    assert API_VERSION in SUPPORTED_API_VERSIONS
    assert negotiate_api_version(None) == API_VERSION
    assert negotiate_api_version(API_VERSION) == API_VERSION
    assert negotiate_api_version(f"v{API_VERSION}") == API_VERSION


@pytest.mark.parametrize("requested", ["2", "v2", "0", "1.0", "", "  ", "latest", "V9"])
def test_unsupported_or_malformed_versions_fail_closed(requested: str) -> None:
    with pytest.raises(EntryError) as refused:
        negotiate_api_version(requested)
    assert (refused.value.code, refused.value.detail) == ("validation_error", "api_version_unsupported")


def test_response_headers_advertise_the_version_and_no_deprecation_by_default() -> None:
    service = HostService(settings(), HostCredentials({TOKEN: Credential("alice", "B")}))
    headers = service.version_headers(API_VERSION)
    assert headers == {API_VERSION_HEADER: API_VERSION}
    assert DEPRECATION_HEADER not in headers and SUNSET_HEADER not in headers


def test_a_configured_deprecation_window_emits_both_standard_headers() -> None:
    deprecated_at = datetime(2026, 12, 1, tzinfo=UTC)
    sunset_at = deprecated_at + timedelta(days=120)
    service = HostService(
        settings(api_deprecation=deprecated_at, api_sunset=sunset_at),
        HostCredentials({TOKEN: Credential("alice", "B")}),
    )
    headers = service.version_headers(API_VERSION)
    assert headers[API_VERSION_HEADER] == API_VERSION
    assert headers[DEPRECATION_HEADER] == f"@{int(deprecated_at.timestamp())}"
    assert headers[SUNSET_HEADER] == "Wed, 31 Mar 2027 00:00:00 GMT"


def test_deprecation_without_an_explicit_sunset_uses_the_policy_minimum_window() -> None:
    deprecated_at = datetime(2026, 12, 1, tzinfo=UTC)
    service = HostService(
        settings(api_deprecation=deprecated_at),
        HostCredentials({TOKEN: Credential("alice", "B")}),
    )
    headers = service.version_headers(API_VERSION)
    assert headers[DEPRECATION_HEADER] == f"@{int(deprecated_at.timestamp())}"
    expected = deprecated_at + MIN_DEPRECATION_WINDOW
    assert headers[SUNSET_HEADER] == expected.strftime("%a, %d %b %Y %H:%M:%S GMT")


def test_a_configured_deprecation_window_is_normalised_to_utc() -> None:
    naive = datetime(2026, 12, 1, 0, 0)
    parsed = settings(api_deprecation=naive, api_sunset=naive + timedelta(days=100))
    assert parsed.api_deprecation == datetime(2026, 12, 1, tzinfo=UTC)
    assert parsed.api_sunset == datetime(2027, 3, 11, tzinfo=UTC)


async def test_the_http_host_advertises_its_version_and_rejects_an_unsupported_one() -> None:
    service = HostService(settings(), HostCredentials({TOKEN: Credential("alice", "B")}))
    transport = httpx.ASGITransport(app=create_app(service))
    body = {"operation": "query", "arguments": {"request": {}}}
    async with httpx.AsyncClient(transport=transport, base_url="http://host") as client:
        refused = await client.post(
            "/v1/call",
            headers={"Authorization": f"Bearer {TOKEN}", API_VERSION_HEADER: "2"},
            json=body,
        )
        assert refused.status_code == 400
        assert refused.json() == {"error": {"code": "validation_error", "detail": "api_version_unsupported"}}
        assert refused.headers[API_VERSION_HEADER.lower()] == API_VERSION


def test_deprecation_and_sunset_are_read_from_the_environment() -> None:
    parsed = settings_from_environment(
        {
            **BASE_ENV,
            API_DEPRECATION_ENV: "2026-12-01T00:00:00+00:00",
            API_SUNSET_ENV: "2027-03-01T00:00:00+00:00",
        }
    )
    assert parsed.api_deprecation == datetime(2026, 12, 1, tzinfo=UTC)
    assert parsed.api_sunset == datetime(2027, 3, 1, tzinfo=UTC)
    service = HostService(parsed, HostCredentials({TOKEN: Credential("alice", "B")}))
    headers = service.version_headers(API_VERSION)
    assert headers[DEPRECATION_HEADER] == f"@{int(datetime(2026, 12, 1, tzinfo=UTC).timestamp())}"
    assert headers[SUNSET_HEADER] == "Mon, 01 Mar 2027 00:00:00 GMT"


@pytest.mark.parametrize("variable", [API_DEPRECATION_ENV, API_SUNSET_ENV])
def test_malformed_version_window_environment_values_fail_closed(variable: str) -> None:
    with pytest.raises(EntryError) as refused:
        settings_from_environment({**BASE_ENV, variable: "not-a-timestamp"})
    assert (refused.value.code, refused.value.detail) == ("validation_error", f"{variable.lower()}_invalid")
    assert "not-a-timestamp" not in str(refused.value)


def test_a_reversed_deprecation_window_is_refused() -> None:
    deprecated_at = datetime(2027, 3, 1, tzinfo=UTC)
    with pytest.raises(EntryError) as refused:
        settings(api_deprecation=deprecated_at, api_sunset=deprecated_at - timedelta(days=1))
    assert (refused.value.code, refused.value.detail) == ("validation_error", "api_sunset_not_after_deprecation")


def test_a_deprecation_window_shorter_than_the_policy_minimum_is_refused() -> None:
    deprecated_at = datetime(2026, 12, 1, tzinfo=UTC)
    with pytest.raises(EntryError) as refused:
        settings(
            api_deprecation=deprecated_at,
            api_sunset=deprecated_at + MIN_DEPRECATION_WINDOW - timedelta(seconds=1),
        )
    assert (refused.value.code, refused.value.detail) == ("validation_error", "api_deprecation_window_too_short")
    exact = settings(api_deprecation=deprecated_at, api_sunset=deprecated_at + MIN_DEPRECATION_WINDOW)
    assert exact.api_sunset is not None
    assert exact.api_sunset - deprecated_at == MIN_DEPRECATION_WINDOW
