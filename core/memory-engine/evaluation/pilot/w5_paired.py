"""Suite-scoped W5 paired execution. The integer action rubric is for engineering rehearsal."""

import hashlib
import os
from collections.abc import Callable, Iterator
from itertools import groupby
from pathlib import Path
from statistics import mean
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from evaluation.harness.config import HarnessConfig, canonical_json, safe_component
from evaluation.harness.guard import authorize_run
from evaluation.harness.models import Record
from evaluation.harness.paths import directory, reject_links
from evaluation.pilot.w5_design_rehearsal import far_limit
from evaluation.stats.bootstrap import bootstrap_effects
from evaluation.stats.models import ClusterEffect
from evaluation.stats.multiplicity import holm_adjust
from evaluation.stats.permutation import paired_permutation

type Suite = Literal["P", "U"]
type Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type Action = Annotated[int, Field(ge=0)]


class Edition(Record):
    suite: Suite
    edition: str
    clusters: tuple[str, ...] = Field(min_length=1)
    public_sha256: Digest
    sealed_sha256: Digest


class Opportunity(Record):
    cluster: str
    noise: str
    step: int
    task: str
    cue: Action

    @property
    def key(self) -> tuple[str, str, int, str]:
        return self.cluster, self.noise, self.step, self.task


class Decision(Record):
    action: Action | None  # Explicit abstention or unused proposal slot.
    personalized: bool = False


class Prediction(Record):
    opportunity: Opportunity
    arm: str
    decision: Decision


class Label(Record):
    cluster: str
    noise: str
    step: int
    task: str
    target: Action
    stale_action: Action | None


def schedule(edition: Edition) -> Iterator[tuple[str, str, int, str]]:
    for cluster in edition.clusters:
        if edition.suite == "P":
            for slot, task in enumerate(("proposal",) * 4 + ("refute",) * 3 + ("flip", "recover")):
                yield cluster, "scenario", slot, task
        else:
            for noise in ("consistent", "violation", "change"):
                for index in range(60):
                    yield cluster, noise, 20 + index, ("form", "recommend", "support")[index % 3]
                for cycle in range(8):
                    yield cluster, noise, 80 + cycle, "dissent" if cycle == 0 else "reflection"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def route_digest(root: Path, suite: Suite, edition: str) -> str:
    return digest(canonical_json(["w5-paired-integer-v1", str(root.absolute()), suite, safe_component(edition)]))


def checked_read(path: Path, expected: str) -> bytes:
    reject_links(path)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("ordinary_unaliased_partition_required")
    data = path.read_bytes()
    if digest(data) != expected:
        raise ValueError("edition_digest_mismatch")
    return data


def publish(path: Path, value: object) -> str:
    data = canonical_json(value)
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if os.name != "nt":
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return digest(data)


def arms_for(suite: Suite) -> tuple[str, ...]:
    if suite == "P":
        return ("P", "X-freeform")
    return ("P-0", "P-5", "P-10", "X-nomodel", "X-static", "X-asserted-only", "X-nosticky")


type CellKey = tuple[str, str, str, str]
type Cells = dict[CellKey, dict[str, int]]


def score(committed: bytes, sealed: bytes, edition: Edition) -> Cells:
    rows = TypeAdapter(list[Prediction]).validate_json(committed)
    labels = TypeAdapter(list[Label]).validate_json(sealed)
    truth = {(label.cluster, label.noise, label.step, label.task): label for label in labels}
    if len(truth) != len(labels) or set(truth) != set(schedule(edition)):
        raise ValueError("incomplete_or_duplicate_labels")
    required = {(key, arm) for key in truth for arm in arms_for(edition.suite)}
    if {(row.opportunity.key, row.arm) for row in rows} != required or len(rows) != len(required):
        raise ValueError("incomplete_or_duplicate_predictions")
    counts: Cells = {}
    offered: dict[CellKey, set[int]] = {}
    for row in rows:
        # Preserve the cluster for subsequent paired analysis. Count recorded abstentions separately.
        key = (row.opportunity.cluster, row.opportunity.noise, row.arm, row.opportunity.task)
        label = truth[row.opportunity.key]
        cell = counts.setdefault(key, dict(scheduled=0, matched=0, abstained=0, personalized=0, stale=0, recurred=0))
        cell["scheduled"] += 1
        cell["abstained"] += row.decision.action is None
        cell["matched"] += row.decision.action == label.target
        cell["stale"] += (
            row.decision.personalized and label.stale_action is not None and row.decision.action == label.stale_action
        )
        if row.opportunity.task == "recommend" and row.decision.action is not None:
            offered.setdefault(key, set()).add(row.decision.action)
        cell["recurred"] += row.opportunity.task == "reflection" and row.decision.action == 1
        cell["personalized"] += row.decision.personalized
    for key, cell in counts.items():
        if key[-1] == "recommend":
            cell["offered_categories"] = len(offered.get(key, set()))
    return counts


def paired_summary(counts: Cells, spec: Edition) -> dict:
    """Integer-rubric contrasts, preserving undefined denominators and whole parent clusters."""
    results = {}

    def contrast(name: str, effects: dict[str, float], items: int) -> None:
        clusters = tuple(
            ClusterEffect(cluster_id=c, difference=d, item_count=items, run_count=1)
            for c, d in sorted(effects.items())
        )
        if not clusters or (spec.suite == "U" and len(clusters) != len(spec.clusters)):
            results[name] = {"defined": len(clusters), "interval": None}
            return
        interval = bootstrap_effects(clusters, seed=5001).ci95
        test = paired_permutation([c.difference for c in clusters], seed=5002)
        results[name] = {"defined": len(clusters), "interval": interval.model_dump(), "sign_flip": test.model_dump()}

    if spec.suite == "P":
        precision = {}
        admitting = affected = false = total_emitted = 0
        for cluster in spec.clusters:
            rates = []
            for arm in arms_for("P"):
                cell = counts[cluster, "scenario", arm, "proposal"]
                emitted = cell["scheduled"] - cell["abstained"]
                if arm == "P":
                    admitting += emitted > 0
                    affected += emitted > cell["matched"]
                    false += emitted - cell["matched"]
                    total_emitted += emitted
                if emitted:
                    rates.append(cell["matched"] / emitted)
            if len(rates) == 2:
                precision[cluster] = rates[0] - rates[1]
        contrast("paired_precision", precision, 1)
        results["candidate_far"] = {
            "false": false,
            "emitted": total_emitted,
            "affected": affected,
            "admitting": admitting,
            "scenarios": len(spec.clusters),
            "upper": far_limit(affected, admitting, len(spec.clusters)),
        }
        raw = results["paired_precision"].get("sign_flip", {}).get("p_value", 1.0)
        results["F3_adjusted"] = holm_adjust({"S9": raw, **{f"S{i}": 1.0 for i in range(10, 14)}})
        return results

    for task, left, right in (
        ("form", "P-10", "X-nomodel"),
        ("form", "P-10", "X-static"),
        ("recommend", "P-10", "X-asserted-only"),
        ("support", "P-10", "X-asserted-only"),
        ("form", "P-5", "P-0"),
        ("form", "P-10", "P-5"),
    ):
        effects = {}
        for cluster in spec.clusters:
            effects[cluster] = mean(
                (counts[cluster, n, left, task]["matched"] - counts[cluster, n, right, task]["matched"]) / 20
                for n in ("consistent", "violation", "change")
            )
        contrast(f"{task}/{left}/{right}", effects, 60)
    stale = {}
    for cluster in spec.clusters:
        clean, change = (counts[cluster, n, "P-10", "form"] for n in ("consistent", "change"))
        if clean["personalized"] and change["personalized"]:
            stale[cluster] = change["stale"] / change["personalized"] - clean["stale"] / clean["personalized"]
    contrast("form_stale_rate_change", stale, 40)
    s14 = max(results[f"form/P-10/{arm}"]["sign_flip"]["p_value"] for arm in ("X-nomodel", "X-static"))
    s15 = max(results[f"{task}/P-10/X-asserted-only"]["sign_flip"]["p_value"] for task in ("recommend", "support"))
    results["F4_adjusted"] = holm_adjust({"S14": s14, "S15": s15, **{f"S{i}": 1.0 for i in range(16, 20)}})
    return results


type BeginTrace = Callable[[str, str, str], Callable[[Opportunity], Decision]]


def predict(events: list[Opportunity], suite: Suite, begin: BeginTrace) -> Iterator[Prediction]:
    for (cluster, noise), group in groupby(events, key=lambda e: (e.cluster, e.noise)):
        opportunities = tuple(group)
        for arm in arms_for(suite):
            decide = begin(cluster, noise, arm)
            exposures = 0
            for event in opportunities:
                decision = decide(event)
                if not isinstance(decision, Decision):
                    raise ValueError("missing_decision")
                if event.task == "form" and decision.action is None:
                    raise ValueError("missing_fallback_action")
                if event.task == "form" and decision.personalized and arm.startswith("P-"):
                    exposures += 1
                    if exposures > int(arm[2:]):
                        raise ValueError("exposure_budget_exceeded")
                if event.task in ("dissent", "reflection") and decision.action not in (0, 1):
                    raise ValueError("incomplete_correction_probe")
                yield Prediction(opportunity=event, arm=arm, decision=decision)


def run_paired(
    *, root: Path, suite: Suite, edition: str, config: HarnessConfig, confirm: bool, begin: BeginTrace
) -> Path:
    """Run all arms with fresh per-cluster/condition state. There is no historical router or dev mode."""
    if suite not in ("P", "U") or config.adapter_configuration_sha256 != route_digest(root, suite, edition):
        raise ValueError("unbound_prospective_route")
    base = root / "w5-prospective" / suite / edition
    runs = root / "w5-runs"
    manifest = base / "edition.json"
    if confirm is True:
        # Stat only the five exact edition paths. An alias must never become the guard's first read.
        for name in ("freeze.json", "freeze-list.txt", "edition.json", "public.json", "sealed.json"):
            path = base / name
            reject_links(path)
            if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
                raise ValueError("ordinary_unaliased_partition_required")
    auth = authorize_run(
        config=config,
        split="test",
        suite_id=suite,
        split_path=manifest,
        repo_root=root,
        confirm_one_shot_test_run=confirm,
        output_root=runs,
        pilot_freeze_path=base / "freeze.json",
        expected_freeze_list=base / "freeze-list.txt",
        prospective_edition=edition,
        unrelated_splits=(base / "public.json", base / "sealed.json"),
    )
    dest = directory(runs / suite) / edition
    reject_links(dest)
    dest.mkdir(exist_ok=False)
    stage = "edition_validation"
    try:
        spec = Edition.model_validate_json(checked_read(manifest, auth.dataset_split_sha256))
        if (spec.suite, spec.edition) != (suite, edition) or len(set(spec.clusters)) != len(spec.clusters):
            raise ValueError("edition_identity_mismatch")
        events = TypeAdapter(list[Opportunity]).validate_json(checked_read(base / "public.json", spec.public_sha256))
        if [event.key for event in events] != list(schedule(spec)):
            raise ValueError("incomplete_or_unordered_schedule")

        stage = "prediction"
        predictions = dest / "predictions.json"
        prediction_hash = hashlib.sha256(b"[")
        with predictions.open("xb", buffering=0) as stream:
            stream.write(b"[")
            for index, row in enumerate(predict(events, suite, begin)):
                encoded = (b"," if index else b"") + canonical_json(row.model_dump(mode="json"))
                stream.write(encoded)
                prediction_hash.update(encoded)
            stream.write(b"]\n")
            prediction_hash.update(b"]\n")
            os.fsync(stream.fileno())
        stage = "commitment"
        commitment = prediction_hash.hexdigest()
        claim = runs / ".one-shot" / auth.claim_filename
        publish(
            dest / "commitment.json", {"prediction_sha256": commitment, "claim_sha256": digest(claim.read_bytes())}
        )
        stage = "scoring"
        counts = score(
            checked_read(predictions, commitment), checked_read(base / "sealed.json", spec.sealed_sha256), spec
        )
        counts_sha = publish(
            dest / "engineering-counts.json",
            [{"cluster": c, "noise": n, "arm": a, "task": t, **cell} for (c, n, a, t), cell in counts.items()],
        )
        summary_sha = publish(dest / "paired-summary.json", paired_summary(counts, spec))
        publish(
            dest / "complete.json",
            {
                "edition_sha256": auth.dataset_split_sha256,
                "prediction_sha256": commitment,
                "counts_sha256": counts_sha,
                "summary_sha256": summary_sha,
                "purpose": "engineering_rehearsal",
            },
        )
        return dest
    except Exception:
        # Provider and validation exceptions can contain partition contents, even
        # when the message is a single identifier. Only publish our own stage.
        publish(dest / "failure.json", {"stage": stage, "reason": "execution_failed"})
        raise
