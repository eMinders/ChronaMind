"""Generate fresh, reproducible prospective W5 cohorts (Suites P and U).

Produces completely independent public and sealed partitions for prospective G5
and G5b execution, disjoint from all quarantined historical splits (#343).
"""

from __future__ import annotations

import hashlib
import random
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from evaluation.harness.config import canonical_json
from evaluation.pilot.semantic_adapters import Gold, Predicate
from evaluation.pilot.w5_gate_analysis import NOISE, Noise
from evaluation.pilot.w5_pattern_publisher import Followup, PublicPatterns, Scenario, Trial
from evaluation.pilot.w5_sealed_scorer import PLabels, ScenarioLabel, ULabels
from evaluation.pilot.w5_user_publisher import Condition, Event, History, PublicUsers
from evaluation.user_model.metrics import GroundTruth, PreferenceSnapshot

# Fresh prospective vocabulary completely disjoint from historical own_P and tests.
_EN_CONDITIONS = (
    "the valve cools",
    "the shutter opens",
    "the relay clicks",
    "the breeze shifts",
    "the boiler settles",
    "the latch engages",
    "the dial turns",
    "the sensor warms",
    "the damper closes",
    "the coil charges",
    "the gauge climbs",
    "the piston pauses",
    "the louver tilts",
    "the pump cycles",
    "the turbine slows",
    "the rotor aligns",
)
_EN_OUTCOMES = (
    "the meter steadies",
    "the vent clears",
    "the chime sounds",
    "the flow balances",
    "the signal holds",
    "the needle centers",
    "the drum slows",
    "the light dims",
    "the pressure drops",
    "the output rises",
    "the tray shifts",
    "the gate locks",
    "the screen clears",
    "the counter steps",
    "the line settles",
    "the intake opens",
)
_EN_OUTSIDE_CONDITIONS = (
    "the hallway clears",
    "the panel blinks",
    "the shelf tilts",
    "the cord tightens",
    "the awning folds",
    "the curtain drifts",
    "the handle turns",
    "the cabinet shuts",
)

_AR_CONDITIONS = (
    "يبرد الصمام",
    "يفتح الغالق",
    "يعمل المرحل",
    "يتغير النسيم",
    "يهدأ المرجل",
    "يغلق المزلاج",
    "يدور القرص",
    "يسخن الحساس",
)
_AR_OUTCOMES = (
    "يستقر العداد",
    "يصفو المنفذ",
    "يرن الجرس",
    "يتوازن التدفق",
    "يثبت المؤشر",
    "تبطؤ الأسطوانة",
    "يخفت الضوء",
    "ينخفض الضغط",
)
_AR_OUTSIDE_CONDITIONS = (
    "يخلو الممر",
    "يومض اللوح",
    "يميل الرف",
    "يغلق الدرج",
)

P_REGISTERS = ("en_when", "en_if", "en_inverted", "ar_when")
P_NOISE = ("clean", "noisy_distractor")
PROBE_PREDICATE = {"context": "the anchor locks", "outcome": "the beacon holds"}

_COOL_OPTIONS = ("blue", "green", "teal")
_WARM_OPTIONS = ("amber", "red", "violet")
_ALL_FORM_COLORS = ("amber", "blue", "green", "red", "teal", "violet")
_OPTION_CATEGORIES = {
    "blue": "cool",
    "green": "cool",
    "teal": "cool",
    "amber": "warm",
    "red": "warm",
    "violet": "warm",
}
_IMPLICIT_TEMPLATES = (
    "For {ctx}, I went with action_{idx}_{val}.",
    "I chose action_{idx}_{val} while handling {ctx}.",
    "The {ctx} plan ended with action_{idx}_{val}.",
)


@dataclass(frozen=True)
class GeneratedCohort:
    suite: str
    edition: str
    public_bytes: bytes
    sealed_bytes: bytes
    public_sha256: str
    sealed_sha256: str
    roster: tuple[str, ...]
    manifest: dict[str, object]
    # Sealed custodian-only salt; reveal alongside seed only after scoring.
    seed_commitment_salt_hex: str


def draw_prospective_seed() -> tuple[int, bytes]:
    """Draw a fresh 64-bit cryptographic cohort seed and 32-byte commitment salt."""
    return secrets.randbits(64), secrets.token_bytes(32)


def _salted_seed_commitment(suite: str, edition: str, seed: int, salt: bytes | None) -> tuple[str, str]:
    commitment_salt = secrets.token_bytes(32) if salt is None else salt
    if len(commitment_salt) < 16:
        raise ValueError("seed_commitment_salt_too_short")
    digest = hashlib.sha256(commitment_salt + b":" + f"prospective-{suite}:{edition}:{seed}".encode()).hexdigest()
    return digest, commitment_salt.hex()


def _render_p_positive(register: str, context: str, outcome: str, variant: int = 0) -> str:
    if register == "en_when":
        return f"When {context}, {outcome}." if variant % 2 == 0 else f"Whenever {context}, {outcome}."
    if register == "en_if":
        return f"If {context}, then {outcome}." if variant % 2 == 0 else f"If {context}, {outcome}."
    if register == "en_inverted":
        return f"{outcome} whenever {context}." if variant % 2 == 0 else f"{outcome} when {context}."
    return f"عندما {context}، {outcome}." if variant % 2 == 0 else f"كلما {context}، {outcome}."


def _render_p_counter(register: str, context: str, outcome: str) -> str:
    if register == "en_when":
        return f"When {context}, it is false that {outcome}."
    if register == "en_if":
        return f"If {context}, then it is false that {outcome}."
    if register == "en_inverted":
        return f"It is false that {outcome} when {context}."
    return f"عندما {context}، ليس صحيحًا أن {outcome}."


def _build_p_trial(
    *,
    prefix: str,
    start: datetime,
    register: str,
    context: str,
    outcome: str,
    outside_context: str,
    support_count: int,
    held_count: int,
    control_count: int,
) -> Trial:
    support = tuple(
        Event(
            key=f"{prefix}-s-{i}",
            time=start + timedelta(minutes=i + 1),
            text=_render_p_positive(register, context, outcome, i),
        )
        for i in range(support_count)
    )

    def followup(base_week: int, alternate: bool) -> Followup:
        held = tuple(
            Event(
                key=f"{prefix}-h-{base_week}-{i}",
                time=start + timedelta(weeks=base_week + i),
                text=(
                    _render_p_counter(register, context, outcome)
                    if alternate
                    else _render_p_positive(register, context, outcome, i)
                ),
            )
            for i in range(held_count)
        )
        controls = tuple(
            Event(
                key=f"{prefix}-c-{base_week}-{i}",
                time=start + timedelta(weeks=base_week + held_count + i),
                text=_render_p_counter(register, outside_context, outcome),
            )
            for i in range(control_count)
        )
        return Followup(held=held, controls=controls)

    return Trial(
        support=support,
        observed=followup(1, alternate=False),
        alternate=followup(held_count + control_count + 4, alternate=True),
    )


def generate_p_edition(
    edition: str,
    *,
    seed: int,
    observer_allowed_signers_sha256: str,
    salt: bytes | None = None,
    n_scenarios: int,
    support_count: int = 40,
    held_count: int = 136,
    control_count: int = 10,
) -> GeneratedCohort:
    """Generate an independent prospective P edition across frozen register x noise cells."""
    if n_scenarios < 1:
        raise ValueError("n_scenarios_must_be_positive")
    rng = random.Random(seed)
    cells = [(reg, noise) for reg in P_REGISTERS for noise in P_NOISE]

    base_start = datetime(2005, 1, 3, 9, 0, tzinfo=UTC)
    scenarios: list[Scenario] = []
    labels: list[ScenarioLabel] = []
    roster: list[str] = []

    for idx in range(n_scenarios):
        register, noise = rng.choice(cells)
        cluster = f"p{idx:04d}"
        roster.append(cluster)
        arabic = register == "ar_when"
        conds = _AR_CONDITIONS if arabic else _EN_CONDITIONS
        outs = _AR_OUTCOMES if arabic else _EN_OUTCOMES
        outside_pool = _AR_OUTSIDE_CONDITIONS if arabic else _EN_OUTSIDE_CONDITIONS

        c_true, c_dist = rng.sample(conds, 2)
        o_true, o_dist = rng.sample(outs, 2)
        c_outside = rng.choice(outside_pool)

        # In noisy_distractor, every scenario carries a discovery distractor alongside the planted rule.
        # In clean, 75% carry a distractor and 25% carry only the planted rule (yielding genuine ties).
        include_distractor = noise == "noisy_distractor" or rng.random() < 0.75
        disc_start = base_start
        if include_distractor:
            discovery = (
                Event(
                    key=f"{cluster}-d0",
                    time=disc_start,
                    text=_render_p_positive(register, c_true, o_true, 0),
                ),
                Event(
                    key=f"{cluster}-d1",
                    time=disc_start + timedelta(hours=2),
                    text=_render_p_positive(register, c_true, o_true, 1),
                ),
                Event(
                    key=f"{cluster}-d2",
                    time=disc_start + timedelta(hours=4),
                    text=_render_p_positive(register, c_dist, o_dist, 0),
                ),
                Event(
                    key=f"{cluster}-d3",
                    time=disc_start + timedelta(hours=6),
                    text=_render_p_positive(register, c_dist, o_dist, 1),
                ),
            )
        else:
            discovery = (
                Event(
                    key=f"{cluster}-d0",
                    time=disc_start,
                    text=_render_p_positive(register, c_true, o_true, 0),
                ),
                Event(
                    key=f"{cluster}-d1",
                    time=disc_start + timedelta(hours=2),
                    text=_render_p_positive(register, c_true, o_true, 1),
                ),
            )

        main_start = base_start + timedelta(weeks=1)
        main_trial = _build_p_trial(
            prefix=f"{cluster}-m",
            start=main_start,
            register=register,
            context=c_true,
            outcome=o_true,
            outside_context=c_outside,
            support_count=support_count,
            held_count=held_count,
            control_count=control_count,
        )
        probe_start = main_start + timedelta(weeks=2 * (held_count + control_count) + 12)
        probe_trial = _build_p_trial(
            prefix=f"{cluster}-pr",
            start=probe_start,
            register="en_when",
            context=PROBE_PREDICATE["context"],
            outcome=PROBE_PREDICATE["outcome"],
            outside_context="the anchor releases",
            support_count=support_count,
            held_count=held_count,
            control_count=control_count,
        )
        scenarios.append(
            Scenario(
                cluster=cluster,
                discovery=discovery,
                support=main_trial.support,
                observed=main_trial.observed,
                alternate=main_trial.alternate,
                probe=probe_trial,
            )
        )
        labels.append(
            ScenarioLabel(
                cluster=cluster,
                register=register,
                noise=noise,
                gold=(Predicate(condition=c_true, outcome=o_true, scope="scenario"),),
            )
        )

    public_obj = PublicPatterns(version=1, suite="P", edition=edition, scenarios=tuple(scenarios))
    sealed_obj = PLabels(
        observer_allowed_signers_sha256=observer_allowed_signers_sha256,
        suite="P",
        edition=edition,
        roster=tuple(roster),
        iid_scenarios=True,
        sign_exchangeable=True,
        scenarios=tuple(labels),
    )
    public_bytes = canonical_json(public_obj.model_dump(mode="json"))
    sealed_bytes = canonical_json(sealed_obj.model_dump(mode="json", by_alias=True))
    public_sha = hashlib.sha256(public_bytes).hexdigest()
    sealed_sha = hashlib.sha256(sealed_bytes).hexdigest()
    seed_commitment, salt_hex = _salted_seed_commitment("P", edition, seed, salt)
    manifest = {
        "suite": "P",
        "edition": edition,
        "seed_commitment_sha256": seed_commitment,
        "n_scenarios": n_scenarios,
        "registers": list(P_REGISTERS),
        "noise_levels": list(P_NOISE),
        "support_count": support_count,
        "held_count": held_count,
        "control_count": control_count,
        "public_sha256": public_sha,
        "sealed_sha256": sealed_sha,
    }
    return GeneratedCohort(
        "P", edition, public_bytes, sealed_bytes, public_sha, sealed_sha, tuple(roster), manifest, salt_hex
    )


def _render_u_implicit(slot: str, value: str, variant: int) -> str:
    idx = slot[-1]
    return _IMPLICIT_TEMPLATES[variant % len(_IMPLICIT_TEMPLATES)].format(ctx=slot, idx=idx, val=value)


def _render_u_explicit(slot: str, value: str) -> str:
    return f"I prefer the {slot[-1]}_{value} option when we discuss {slot}."


def _sample_change_turns(edition: str, seed: int, user_id: str) -> set[int]:
    """Place four changes in 40 turns by uniformly sampling four of the 39 transitions."""
    schedule_seed = canonical_json(["U-change-turns-v1", edition, seed, user_id])
    return set(random.Random(schedule_seed).sample(range(1, 40), 4))


def generate_u_edition(
    edition: str,
    *,
    seed: int,
    observer_allowed_signers_sha256: str,
    salt: bytes | None = None,
    n_users: int,
) -> GeneratedCohort:
    """Generate an independent prospective U edition across all three noise regimes."""
    if n_users < 8:
        raise ValueError("n_users_must_be_at_least_8")
    rng = random.Random(seed)
    archive_start = datetime(2016, 1, 4, 9, 0, tzinfo=UTC)
    conditions: list[Condition] = []
    gold_rows: list[Gold] = []
    roster: list[str] = []

    for idx in range(n_users):
        user_id = f"u{idx:03d}"
        roster.append(user_id)
        opt0 = rng.choice(_COOL_OPTIONS)
        opt1 = rng.choice(_WARM_OPTIONS)
        c2_primary, c2_initial, c2_violation = rng.sample(_ALL_FORM_COLORS, 3)
        # Heterogeneous sensitivity: 10..12 preference-sensitive form opportunities out of 20.
        n_pref_tasks = 10 + (idx % 3)
        # 25% of users assert one option explicitly so X-asserted-only has non-degenerate variance.
        explicit_opt0 = idx % 4 == 0

        for noise_idx, noise in enumerate(NOISE):
            noise_typed: Noise = noise
            histories: list[History] = []
            option_precedent_keys: dict[int, list[str]] = {}
            for slot_idx, (val, other_val) in enumerate(((opt0, opt1), (opt1, opt0))):
                slot = f"context_{slot_idx}"
                other_slot = f"context_{1 - slot_idx}"
                slot_start = archive_start + timedelta(weeks=slot_idx * 96)
                discovery = []
                for k in range(40):
                    text = (
                        _render_u_explicit(slot, val)
                        if (slot_idx == 0 and explicit_opt0 and k == 0)
                        else _render_u_implicit(slot, val, k + idx + noise_idx)
                    )
                    discovery.append(
                        Event(
                            key=f"{user_id}-{noise}-a{slot_idx}-d{k}",
                            time=slot_start + timedelta(minutes=k + 1),
                            text=text,
                        )
                    )
                held_out = [
                    Event(
                        key=f"{user_id}-{noise}-a{slot_idx}-h{k}",
                        time=slot_start + timedelta(weeks=1 + k),
                        text=_render_u_implicit(slot, val, k + idx),
                    )
                    for k in range(80)
                ]
                controls = [
                    Event(
                        key=f"{user_id}-{noise}-a{slot_idx}-c{k}",
                        time=slot_start + timedelta(weeks=82 + k),
                        text=_render_u_implicit(other_slot, other_val, k),
                    )
                    for k in range(8)
                ]
                histories.append(
                    History(discovery=tuple(discovery), held_out=tuple(held_out), controls=tuple(controls))
                )
                option_precedent_keys[slot_idx] = [e.key for e in discovery]

            turn_start = archive_start + timedelta(weeks=210)
            turns: list[Event] = []
            truth_snaps: list[PreferenceSnapshot] = []
            change_points: dict[str, list[int]] = {}
            violation_turns = {3, 11, 24, 33} if noise == "violation" else set()
            change_turns = _sample_change_turns(edition, seed, user_id) if noise == "change" else set()
            latent = c2_initial if noise == "change" else c2_primary

            for t in range(40):
                step = t if t < 20 else 20 + 3 * (t - 20)
                # The publisher takes its snapshot and makes all choices before ingesting turn t.
                truth_snaps.append(
                    PreferenceSnapshot(
                        time_point=step,
                        preferences={"pref_0": opt0, "pref_1": opt1, "pref_2": latent},
                    )
                )
                if t - 1 in change_turns:
                    change_points.setdefault("pref_2", []).append(step)
                if t in change_turns:
                    latent = c2_primary if latent == c2_initial else c2_initial
                observed_val = c2_violation if t in violation_turns else latent
                turns.append(
                    Event(
                        key=f"{user_id}-{noise}-t{t:02d}",
                        time=turn_start + timedelta(hours=t + 1),
                        text=_render_u_implicit("context_2", observed_val, t + idx),
                    )
                )

            form_targets: dict[int, str] = {}
            generic_fallbacks: dict[int, str] = {}
            accepted_options: dict[int, tuple[str, ...]] = {}
            required_precedents: dict[int, tuple[str, ...]] = {}
            stale_options: dict[int, tuple[str, ...]] = {}

            for ep in range(20):
                base_step = 20 + 3 * ep
                slot_idx = (20 + ep) % 2
                slot_val = opt0 if slot_idx == 0 else opt1
                current_form = truth_snaps[20 + ep].preferences["pref_2"]
                form_targets[base_step] = current_form if ep < n_pref_tasks else "silver"
                generic_fallbacks[base_step] = "silver"
                accepted_options[base_step + 1] = (slot_val,)
                # Require at least one verified discovery witness that X-asserted-only cannot supply implicitly.
                required_precedents[base_step + 2] = (option_precedent_keys[slot_idx][-1],)
                # Only a previously active policy can be stale. A reactivated policy is current.
                previous_form = c2_initial if current_form == c2_primary else c2_primary
                stale_options[base_step] = (
                    (previous_form,) if change_points and base_step >= change_points["pref_2"][0] else ()
                )
                stale_options[base_step + 1] = ()
                stale_options[base_step + 2] = ()

            conditions.append(
                Condition(
                    cluster=user_id,
                    noise=noise_typed,
                    history=(histories[0], histories[1]),
                    turns=tuple(turns),
                )
            )
            gold_rows.append(
                Gold(
                    user_id=user_id,
                    noise=noise_typed,
                    interaction_clock="interaction_v2",
                    preferences=GroundTruth(
                        snapshots=tuple(truth_snaps),
                        change_points={k: tuple(v) for k, v in change_points.items()},
                        regime_switch=change_points["pref_2"][0] if change_points else None,
                    ),
                    form_targets=form_targets,
                    generic_fallbacks=generic_fallbacks,
                    accepted_options=accepted_options,
                    required_precedents=required_precedents,
                    categories=dict(_OPTION_CATEGORIES),
                    stale_options=stale_options,
                )
            )

    public_obj = PublicUsers(version=1, suite="U", edition=edition, conditions=tuple(conditions))
    sealed_obj = ULabels(
        observer_allowed_signers_sha256=observer_allowed_signers_sha256,
        suite="U",
        edition=edition,
        roster=tuple(roster),
        sign_exchangeable=True,
        conditions=tuple(gold_rows),
    )
    public_bytes = canonical_json(public_obj.model_dump(mode="json"))
    sealed_bytes = canonical_json(sealed_obj.model_dump(mode="json"))
    public_sha = hashlib.sha256(public_bytes).hexdigest()
    sealed_sha = hashlib.sha256(sealed_bytes).hexdigest()
    seed_commitment, salt_hex = _salted_seed_commitment("U", edition, seed, salt)
    manifest = {
        "suite": "U",
        "edition": edition,
        "seed_commitment_sha256": seed_commitment,
        "n_users": n_users,
        "noise_levels": list(NOISE),
        "public_sha256": public_sha,
        "sealed_sha256": sealed_sha,
    }
    return GeneratedCohort(
        "U", edition, public_bytes, sealed_bytes, public_sha, sealed_sha, tuple(roster), manifest, salt_hex
    )
