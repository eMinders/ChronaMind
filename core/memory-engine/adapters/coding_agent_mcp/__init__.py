"""MCP stdio adapter for coding-agent memory workflows.

The adapter is deliberately transport-only. It sends every operation to the
engine host's single ``POST /v1/call`` endpoint and contains no engine or DB
imports.
"""

from .client import AdapterConfig, CallClient, TransportError

__all__ = ["AdapterConfig", "CallClient", "TransportError"]
