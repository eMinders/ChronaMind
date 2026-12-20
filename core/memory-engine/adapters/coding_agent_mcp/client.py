"""HTTP-only client for the coding-agent MCP adapter."""

from __future__ import annotations

import ipaddress
import json
import os
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import SplitResult, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class TransportError(RuntimeError):
    """A static transport failure that is safe to return from an MCP tool."""


@dataclass(frozen=True, slots=True)
class AdapterConfig:
    """The endpoint and separated credentials used by the adapter."""

    endpoint: str
    tier_b_token: str
    tier_c_token: str
    timeout_seconds: float = 30.0
    delete_confirmation: str | None = None

    def __post_init__(self) -> None:
        parsed = _parse_endpoint(self.endpoint)
        if parsed.scheme == "http" and not _is_loopback(parsed.hostname):
            raise TransportError("remote_http_disallowed")
        if parsed.scheme not in {"http", "https"} or parsed.path.rstrip("/") != "/v1/call":
            raise TransportError("endpoint_must_be_v1_call")
        if not self.tier_b_token or not self.tier_c_token:
            raise TransportError("tier_b_and_tier_c_tokens_required")
        if self.tier_b_token == self.tier_c_token:
            raise TransportError("tier_credentials_must_be_separated")

    @classmethod
    def from_environment(cls) -> AdapterConfig:
        endpoint = os.environ.get("CHRONAMIND_API_URL", "http://127.0.0.1:8100/v1/call").rstrip("/")
        tier_b_token = os.environ.get("CHRONAMIND_TIER_B_TOKEN", "")
        tier_c_token = os.environ.get("CHRONAMIND_TIER_C_TOKEN", "")
        confirmation = os.environ.get("CHRONAMIND_DELETE_CONFIRMATION") or None
        return cls(endpoint, tier_b_token, tier_c_token, delete_confirmation=confirmation)


class CallClient:
    """Send engine calls through the one supported HTTP endpoint."""

    def __init__(self, config: AdapterConfig) -> None:
        self._config = config

    def call(self, operation: str, arguments: dict[str, Any], *, tier: str) -> Any:
        """POST one operation using the credential assigned to its tier."""
        if tier == "B":
            token = self._config.tier_b_token
        elif tier == "C":
            token = self._config.tier_c_token
        else:
            raise TransportError("unsupported_tier")
        body = json.dumps({"operation": operation, "arguments": arguments}, separators=(",", ":")).encode("utf-8")
        request = Request(
            self._config.endpoint,
            data=body,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _NO_REDIRECT_OPENER.open(request, timeout=self._config.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            try:
                payload = json.loads(error.read().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise TransportError("http_error") from None
            raise TransportError(_error_code(payload)) from None
        except (OSError, URLError, ValueError, UnicodeDecodeError):
            raise TransportError("transport_error") from None
        if not isinstance(payload, dict) or "result" not in payload:
            raise TransportError("invalid_call_response")
        return payload["result"]


def _error_code(payload: object) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            return error["code"]
    return "http_error"


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        raise TransportError("redirect_not_allowed")


def _build_opener():
    """Keep credentials off environment-configured proxies, including loopback HTTP."""
    return build_opener(ProxyHandler({}), _NoRedirectHandler)


_NO_REDIRECT_OPENER = _build_opener()


def _parse_endpoint(endpoint: str) -> SplitResult:
    parsed = urlsplit(endpoint)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname:
        raise TransportError("endpoint_invalid")
    return parsed


def _is_loopback(hostname: str | None) -> bool:
    if hostname is None:
        return False
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


__all__ = ["AdapterConfig", "CallClient", "TransportError"]
