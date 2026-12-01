"""Public Python contract for artifact statistics, visible source references and source digests.

``Engine.call`` returns these types from ``stats`` and from the provenance bundle on
``query`` and ``get``. Clients supplying an ingestion source use the same canonical digest.
"""

from custom_memory_engine.engine.statistics import ArtifactStats
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.scope.provenance import VisibleReference

__all__ = ["ArtifactStats", "VisibleReference", "canonical_hash"]
