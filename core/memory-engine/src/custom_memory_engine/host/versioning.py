"""Wire-protocol version negotiation and deprecation signaling (``V2-D17``).

The URL carries the major version (``/v1/call``), and the optional ``X-CME-API-Version`` header lets a caller
negotiate the same major version explicitly. Every ``/v1/call`` response advertises the negotiated version; an
unsupported version is refused fail-closed, never guessed. The deprecation window (``Deprecation`` / ``Sunset``
response headers) is read once at start-up from ``CME_HOST_API_DEPRECATION`` / ``CME_HOST_API_SUNSET`` and validated
by :class:`~custom_memory_engine.host.service.HostSettings`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

from custom_memory_engine.api.entry import EntryError

API_DEPRECATION_ENV = "CME_HOST_API_DEPRECATION"
API_SUNSET_ENV = "CME_HOST_API_SUNSET"

API_VERSION = "1"
API_VERSION_HEADER = "X-CME-API-Version"
DEPRECATION_HEADER = "Deprecation"
SUNSET_HEADER = "Sunset"
SUPPORTED_API_VERSIONS: frozenset[str] = frozenset({API_VERSION})
#: ``V2-D17`` minimum deprecation window: 90 days or one minor release, whichever is longer.
MIN_DEPRECATION_WINDOW = timedelta(days=90)


def negotiate_api_version(requested: str | None) -> str:
    """Resolve an optional ``X-CME-API-Version`` request header to a supported canonical version.

    An absent header means the route's major version. A present header must name a supported major version exactly
    (an optional leading ``v`` mirrors the URL prefix). Anything else fails closed with ``validation_error`` and the
    static detail ``api_version_unsupported`` — an unknown version is never silently downgraded to the current one.
    """
    if requested is None:
        return API_VERSION
    if isinstance(requested, str):
        candidate = requested.strip()
        normalized = candidate[1:] if candidate[:1] in ("v", "V") else candidate
        if normalized in SUPPORTED_API_VERSIONS:
            return normalized
    raise EntryError("validation_error", "api_version_unsupported")


def version_response_headers(
    version: str = API_VERSION,
    *,
    deprecated_at: datetime | None = None,
    sunset_at: datetime | None = None,
) -> dict[str, str]:
    """The response headers for one wire version: its version, plus ``Deprecation`` / ``Sunset`` when announced.

    ``Deprecation`` uses the RFC 9745 structured-field date (``@<unix seconds>``) and ``Sunset`` the RFC 8594
    HTTP-date. When only one end of the window is configured the other is derived from the policy's 90-day minimum,
    so a deprecated deployment always announces both headers.
    """
    headers = {API_VERSION_HEADER: version}
    if deprecated_at is None and sunset_at is None:
        return headers
    if deprecated_at is None:
        assert sunset_at is not None
        deprecated_at = sunset_at - MIN_DEPRECATION_WINDOW
    if sunset_at is None:
        sunset_at = deprecated_at + MIN_DEPRECATION_WINDOW
    headers[DEPRECATION_HEADER] = f"@{int(deprecated_at.astimezone(UTC).timestamp())}"
    headers[SUNSET_HEADER] = format_datetime(sunset_at.astimezone(UTC), usegmt=True)
    return headers


__all__ = [
    "API_DEPRECATION_ENV",
    "API_SUNSET_ENV",
    "API_VERSION",
    "API_VERSION_HEADER",
    "DEPRECATION_HEADER",
    "MIN_DEPRECATION_WINDOW",
    "SUPPORTED_API_VERSIONS",
    "SUNSET_HEADER",
    "negotiate_api_version",
    "version_response_headers",
]
