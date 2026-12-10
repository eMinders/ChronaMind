"""Start the engine's HTTP host (``E-046``, ``V2-D141``).

Configuration is environment-only, and every variable names a capability rather than a provider:

``CME_DATABASE_URL``        owner-level DSN the pool connects with; each call ``SET LOCAL ROLE``s to
                            ``CME_RUNTIME_ROLE``, so the login role needs ``SET ROLE`` and nothing else
``CME_RUNTIME_ROLE``        the restricted, ``NOSUPERUSER NOBYPASSRLS`` role provisioned by ``security.provisioning``
``CME_SCHEMA``              the managed schema (default ``cme_engine``)
``CME_PROFILE``             optional profile path (``.json``/``.toml``) or packaged profile name; activates source
                            filtering, retention defaults, durable promotion (``V2-D70``), and expiry overrides
``CME_HOST_DEV_MODE``       set ``1`` for local dev only; relaxes the startup requirement for ``CME_PROVENANCE_KEY``
``CME_HOST_TOKENS``         JSON: ``{"<token>": {"principal": "...", "tier": "B"|"C", "admin": false,
                            "delegate": false}}``. ``delegate: true`` is a service token that names the end user per
                            request in the envelope's ``principal`` (``V2-D120``); it cannot also be ``admin``
``CME_PROVENANCE_KEY``      >=32 chars; required unless ``CME_HOST_DEV_MODE=1``. Signs opaque provenance handles
                            (``T-10``, ``V2-D37``); must stay identical across restarts
``CME_DELETION_RECEIPT_KEY``>=32 chars; required. Keys the deletion receipt digests. Same persistence rule
``CME_HOST_RATE_LIMIT_RPS`` per-principal token-bucket rate limit in requests/second (``0.0`` disables with a startup
                            warning in non-dev mode; set explicitly > 0 in production, ``V2-D117`` / ``V2-D141``)
``CME_HOST_HOST``/``PORT``  bind address (default ``127.0.0.1:8100``)

Nothing here reads a provider SDK, a model name or a vendor: the host is the engine's own contract over HTTP.
"""

from __future__ import annotations

import os
import sys

import structlog
import uvicorn

from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.host import (
    CredentialsError,
    HostCredentials,
    HostService,
    create_app,
    settings_from_environment,
)


def main() -> int:
    structlog.configure(processors=[structlog.processors.add_log_level, structlog.processors.JSONRenderer()])
    try:
        settings = settings_from_environment()
        credentials = HostCredentials.from_environment(os.environ.get("CME_HOST_TOKENS"))
    except EntryError as error:
        print(error.detail or error.code, file=sys.stderr)
        return 2
    except CredentialsError as error:
        print(error.code, file=sys.stderr)
        return 2
    # The application owns the pool lifecycle (its lifespan opens and closes it), so nothing here is stateful.
    app = create_app(HostService(settings, credentials))
    uvicorn.run(
        app,
        host=os.environ.get("CME_HOST_HOST", "127.0.0.1"),
        port=int(os.environ.get("CME_HOST_PORT", "8100")),
        log_config=None,  # structlog already owns the output
        access_log=False,  # uvicorn's access log writes paths and clients; the host's own events are content-free
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
