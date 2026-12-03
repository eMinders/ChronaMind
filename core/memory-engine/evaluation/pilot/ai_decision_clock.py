"""Offline synthetic sensitivity experiment for form choices made before ingesting the current turn."""

import asyncio
import json
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from chronamind_cognition.facets import propose_facet
from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.api.facet_predicate import read_observation
from custom_memory_engine.api.runtime import Receipt
from custom_memory_engine.scope.access import ReadSet
from evaluation.pilot import w5_user_publisher as publisher
from evaluation.pilot.semantic_adapters import Trace, score_user_trace
from evaluation.pilot.w5_gate_analysis import Arm
from evaluation.pilot.w5_prospective_generator import generate_u_edition
from evaluation.pilot.w5_public_personalization import Turn
from evaluation.pilot.w5_sealed_scorer import ULabels

EDITION = "ai-synthetic-decision-clock"
POLICIES: tuple[tuple[publisher.UserAdapter, Arm], ...] = (
    ("u-public-v1", "P-10"),
    ("u-public-v2", "P-10"),
    ("u-public-v2", "P-0"),
)


async def predict(
    case: publisher.Condition,
    adapter: publisher.UserAdapter,
    arm: Arm,
    queue: Path,
    *,
    use_facet_proposal: bool = False,
) -> Trace:
    """Run the publisher with a deterministic inference double limited to already ingested sources."""
    scope = f"/u/{case.cluster}/"
    user = CallerContext(case.cluster, "C", False, scope, ReadSet((), ()))
    agent = CallerContext(case.cluster, "B", False, scope, ReadSet((), ()))
    ingested: dict[str, Turn] = {}
    evidence = []

    async def ingest(engine: Any, user: Any, turn: Turn) -> str:
        ingested[turn.key] = turn
        return turn.key

    async def infer(
        engine: Any, agent: Any, *, scope: str, slot: str, source_ids: list[str], method: dict
    ) -> Receipt | None:
        observations = [item for key in source_ids if (item := read_observation(key, scope, ingested[key].text))]
        if use_facet_proposal:
            candidate = propose_facet(observations, scope=scope, slot=slot)
            if candidate is None:
                return None
            value = candidate.predicate.value
        else:
            # Preserve the original decision-clock study's majority double and first-observed tie rule.
            votes = [item.value for item in observations if item.slot == slot and item.value is not None]
            if len(votes) != len(source_ids):
                raise ValueError("unrecognized_synthetic_source")
            value = Counter(votes).most_common(1)[0][0]
        last = ingested[source_ids[-1]]
        evidence[:] = [SimpleNamespace(artifact_id=last.key, semantic_slot=f"preference.{slot}.{value}")]
        return Receipt(last.key, "inferred", last.time)

    async def context(engine: Any, agent: Any, *, scope: str, use: str) -> list:
        return evidence if use == "form" else []

    with patch.multiple(
        publisher,
        ingest=ingest,
        infer_facet=infer,
        personalization_context=context,
        _qualify_option=AsyncMock(return_value={}),
        recommend_option=AsyncMock(return_value=None),
        probe=AsyncMock(return_value=None),
    ):
        rows: Any = await publisher.run_condition_arm(
            UNUSED_ENGINE, user, agent, arm, case, METHODS, queue, adapter=adapter
        )
    decisions = {
        name: [dict(time=20 + i, **rows[i]) for i in range(offset, 60, 3)]
        for offset, name in enumerate(("choices", "recommendations", "support"))
    }
    return Trace.model_validate_json(
        json.dumps(
            dict(
                user_id=case.cluster,
                arm=arm,
                noise=case.noise,
                **decisions,
                **rows[60],
                reflection_rederived=rows[61:],
            )
        )
    )


# Any unexpected engine operation fails immediately. The service boundaries above are local doubles.
UNUSED_ENGINE: Any = object()
METHODS = {key: {} for key in ("form", "option", "probe")}


async def experiment() -> dict:
    """Retain every seed, user and scheduled form, including traces with no personalized actions."""
    seeds = []
    for seed in range(8):
        cohort = generate_u_edition(
            EDITION, seed=seed, n_users=8, salt=bytes(32), observer_allowed_signers_sha256="0" * 64
        )
        public = publisher.PublicUsers.model_validate_json(cohort.public_bytes)
        traces = []
        with TemporaryDirectory() as tmp:
            for case in public.conditions:
                if case.noise in ("consistent", "change"):
                    for adapter, arm in POLICIES:
                        traces.append((adapter, await predict(case, adapter, arm, Path(tmp) / str(len(traces)))))
        labels = ULabels.model_validate_json(cohort.sealed_bytes)
        gold = {(g.user_id, g.noise): g for g in labels.conditions}
        counts: dict[str, Counter] = defaultdict(Counter)
        for adapter, trace in traces:
            row, metrics = score_user_trace(trace, gold[trace.user_id, trace.noise])
            counts[f"{adapter}/{trace.arm}/{trace.noise}"].update(
                users=1,
                correct=row.form_correct,
                scheduled=row.form_scheduled,
                stale=row.stale_actions,
                personalized=row.personalizing_actions,
                undefined_user_rates=int(metrics["UM4"]["value"] is None),
            )
        # A turn-39 switch has no subsequent decision. Earlier switches may already be visible at the first form.
        first_visible = [
            step
            for g in labels.conditions
            if g.noise == "change"
            for step in g.preferences.change_points.get("pref_2", ())
        ]
        seeds.append(
            dict(
                seed=seed,
                changes_before_first_form=sum(s < 20 for s in first_visible),
                changes_first_visible_at_scored_form=sum(s >= 20 for s in first_visible),
                changes_after_last_form=4 * len(labels.roster) - len(first_visible),
                counts=counts,
            )
        )
    return dict(evidence="AI-led offline synthetic sensitivity experiment", edition=EDITION, seeds=seeds)


def main() -> None:
    print(json.dumps(asyncio.run(experiment()), indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
