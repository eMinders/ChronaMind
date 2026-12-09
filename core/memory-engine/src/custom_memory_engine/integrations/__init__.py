"""Optional model, embedding, and reranking provider adapters.

Engine modules accept injected protocols and never import adapters at module import time; only composition
roots (``host.service`` and ``worker.loop``) instantiate them from environment configuration.

Adapters in this package:

* ``openai_compatible`` / ``anthropic_messages`` / ``provider`` / ``wire``: raw ``httpx`` LLM wire clients.
* ``onnx_embedder`` / ``gemini_embedder``: local ONNX and remote Gemini embedding adapters.
* ``cross_encoder``: local ONNX cross-encoder relevance judge.
* ``onnx_assets``: shared ONNX model fingerprinting helper.
"""

from __future__ import annotations

__all__: list[str] = []
