"""HTTP-only client for the coding-agent MCP adapter."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class TransportError(RuntimeError):
    """A static transport failure that is safe to return from an MCP tool."""


@dataclass(frozen=True, slots=True)
class AdapterConfig:
    """The endpoint and separated credentials used by the adapter."""

    endpoint: str
    tier_b_token: str
    tier_c_token: str
    timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if not self.endpoint.rstrip("/").endswith("/v1/call"):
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
        return cls(endpoint, tier_b_token, tier_c_token)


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
            with urlopen(request, timeout=self._config.timeout_seconds) as response:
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


__all__ = ["AdapterConfig", "CallClient", "TransportError"]
