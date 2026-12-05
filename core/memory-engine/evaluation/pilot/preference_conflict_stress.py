"""Run the eight frozen public-evidence conflict scenarios from preference_conflict_stress_plan.md."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluation.pilot.ai_decision_clock import predict
from evaluation.pilot.w5_prospective_generator import generate_u_edition
from evaluation.pilot.w5_user_publisher import PublicUsers, UserAdapter

# Public actions and separately specified durable targets, after each observation at turns 19–24.
CASES = (
    ("stable", "BBBBBB", "BBBBBB"),
    ("single_exception", "BABBBB", "BBBBBB"),
    ("two_exceptions", "BAABBB", "BBBBBB"),
    ("persistent_switch", "BAAAAA", "BAAAAA"),
    ("switch_and_reversion", "BAABBB", "BAABBB"),
    ("interleaved_conflict", "BATBAB", "BBBBBB"),
    ("missing", "B?BBBB", "BBBBBB"),
    ("switch_after_missing", "B?AAAA", "BBAAAA"),
)
VALUES = {"B": "blue", "A": "amber", "T": "teal", "?": "unrecognized"}
POLICIES: tuple[UserAdapter, ...] = ("u-public-v1", "u-public-v2", "u-public-v3")


async def experiment(directory: Path) -> list[dict]:
    cohort = generate_u_edition(
        "invented-conflict-stress-v1", seed=0, n_users=8, salt=bytes(32), observer_allowed_signers_sha256="0" * 64
    )
    template = PublicUsers.model_validate_json(cohort.public_bytes).conditions[0]
    results = []
    predictions = {}
    for name, actions, targets in CASES:
        for policy in POLICIES:
            sequence = "B" * 19 + actions + "B" * 15
            events = tuple(
                turn.model_copy(update={"text": f"For context_2, I went with action_2_{VALUES[action]}."})
                for turn, action in zip(template.turns, sequence, strict=True)
            )
            case = template.model_copy(update={"turns": events})
            trace = await predict(case, policy, "P-10", directory / str(len(results)), use_facet_proposal=True)
            choices = trace.choices[:6]
            key = (actions, policy)
            if predictions.setdefault(key, choices) != choices:
                raise ValueError("identical_public_histories_have_different_choices")
            correct = stale = personalized = 0
            previous = {"blue"}
            for choice, label in zip(choices, targets, strict=True):
                target = VALUES[label]
                correct += choice.action == target
                personalized += choice.personalized
                stale += choice.personalized and choice.action in previous and choice.action != target
                previous.add(target)
            results.append(
                dict(
                    case=name,
                    policy=policy,
                    actions=[c.action for c in choices],
                    correct=correct,
                    scheduled=len(choices),
                    abstained=len(choices) - personalized,
                    stale=stale,
                    personalized=personalized,
                )
            )
    return results


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        print(json.dumps(asyncio.run(experiment(Path(tmp))), indent=2, sort_keys=True, allow_nan=False))
