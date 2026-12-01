"""Development candidate discovery through the production query handler and restricted role."""

from datetime import timedelta

import pytest

from chronamind_cognition.candidates import generate_candidates
from chronamind_cognition.provider import SemanticProvider
from tests.integration.test_api_wiring_lifecycle_db import grounded, world
from tests.integration.test_api_wiring_structure import caller, database  # noqa: F401
from tests.integration.test_hybrid_recall_db import T0
from tests.test_cognition_candidates import _AR, _EN, _METHOD, _PARAPHRASE, _Embedding, _Wire

pytestmark = pytest.mark.integration


async def test_public_discovery_scores_only_grounded_claims_visible_to_the_principal(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _):
        for index, passage in enumerate((_EN, _AR, _PARAPHRASE)):
            await grounded(conn, f"claim-{index}", content=passage)
        await grounded(conn, "other-claim", user="bob", content="private passage")
        result = await generate_candidates(
            engine,
            caller("alice", "B"),
            window_start=T0,
            window_end=T0 + timedelta(days=1),
            method=_METHOD,
            embedder=_Embedding(),
            provider=SemanticProvider(_Wire()),
        )
        (candidate,) = result.candidates
        assert candidate.counts == (3, 0, 0)
        assert candidate.proposal_sources == ("claim-0", "claim-1", "claim-2")
        assert all(item.source_ids == ("t-alice",) for item in candidate.evidence)
