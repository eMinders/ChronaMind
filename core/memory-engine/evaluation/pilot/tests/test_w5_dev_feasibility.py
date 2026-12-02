"""All observations, meter receipts, approvals and prices here are invented."""

import hashlib
import json

import pytest

from evaluation.pilot.w5_dev_budget import NOISE, U_ARMS
from evaluation.pilot.w5_dev_feasibility import analyze


def export() -> dict:
    scenarios = [
        dict(cluster=str(i), register="toy", noise="clear", p_admitted=a, x_admitted=b, p_false=0, x_false=int(i == 0))
        for i, (a, b) in enumerate([(1, 2), (2, 1), (0, 1), (2, 0), (0, 0)])
    ]
    users = [dict(cluster=str(i), gains=[v] * 4) for i, v in enumerate([-0.4, 0.2, 0.3, 0.4])]
    keys = [(s["cluster"], "scenario", arm) for s in scenarios for arm in ("P", "X-freeform")]
    keys += [(u["cluster"], n, a) for u in users for n in NOISE for a in U_ARMS]
    units: list[dict] = [dict(cluster=c, noise=n, arm=a, attempts=[]) for c, n, a in keys]
    units[0]["attempts"] = [
        dict(
            receipt="toy",
            operation="verification",
            latency_seconds=1.25,
            outcome="failed",
            input_tokens=100,
            output_tokens=5,
            extra_usd=0.1,
        )
    ]
    return dict(
        split="development",
        evidence="invented",
        eligibility_record="toy",
        reconciliation_record="toy",
        scorer_revision="toy",
        elapsed_seconds=30,
        tariff=dict(
            revision="toy",
            provider_model_revision="toy",
            retention_policy="toy",
            input_usd_per_million=1.0,
            output_usd_per_million=2.0,
            max_extra_usd_per_attempt=0.1,
            rate_limit_per_minute=20.0,
        ),
        scenarios=scenarios,
        users=users,
        units=units,
    )


def run(data):
    raw = json.dumps(data).encode()
    return analyze(raw, hashlib.sha256(raw).hexdigest(), 1000, 32, 200)


def test_sampling_power_and_charged_failures():
    data = export()
    result = run(data)
    assert result == run(data)
    assert result["expected_defined_pairs"] == 400
    assert result["admission_cells"] == dict(both=2, P_only=1, X_only=1, neither=1)
    assert 0 < result["projected_FAR_upper_at_rounded_counts"] < 0.05
    assert result["S9_MDE80_at_first_Holm"] > 0
    assert 0 < result["approximate_joint_F4_efficacy_power"] < 1
    measured = result["budget"]
    assert measured["projected"]["failed"] == 200
    assert measured["projected"]["usd"] == pytest.approx(200 * 0.10011)
    assert measured["measured_attempts_per_minute"] == 2
    assert measured["observed_attempts_by_operation"] == {"verification": 1}
    assert measured["observed_mean_attempt_seconds"] == 1.25
    assert measured["proposed_max_attempts"] == 1000 * 64 + 32 * 21 * 96
    data["users"][0]["gains"] = [0.1] * 4
    for user in data["users"]:
        user["gains"][3] = 0
    assert run(data)["approximate_joint_F4_efficacy_power"] is None


@pytest.mark.parametrize("fault", ["split", "digest", "missing", "receipt", "counts", "duplicate"])
def test_invalid_inputs(fault):
    data = export()
    if fault == "split":
        data["split"] = "heldout"
    if fault == "missing":
        data["units"].pop()
    if fault == "receipt":
        data["units"][1]["attempts"] = data["units"][0]["attempts"]
    if fault == "counts":
        data["scenarios"][0]["p_false"] = 2
    if fault == "duplicate":
        data["users"][1]["cluster"] = "0"
    with pytest.raises(ValueError):
        if fault == "digest":
            analyze(b"{}", "0" * 64)
        else:
            run(data)


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        (None, None),
        ("absent", "provider_statement_and_digest_required"),
        ("unbound", "provider_statement_and_digest_required"),
        ("tamper", "provider_statement_digest_mismatch"),
        ("model", "provider_statement_revision_mismatch"),
        ("tariff", "provider_statement_revision_mismatch"),
        ("missing_failure", "unmatched_attempt_or_usage"),
        ("usage", "unmatched_attempt_or_usage"),
        ("price", "provider_charge_mismatch"),
        ("orphan", "unattributed_provider_receipt"),
        ("duplicate", "duplicate_provider_receipt"),
    ],
)
def test_metered_evidence_requires_independent_per_attempt_reconciliation(fault, error):
    data = export()
    data["evidence"] = "metered_development"  # Exercise the real contract with invented bytes only.
    receipt = dict(receipt="toy", input_tokens=100, output_tokens=5, billed_usd="0.10011")
    receipts = [receipt]
    statement = dict(provider_model_revision="toy", tariff_revision="toy", receipts=receipts)
    if fault == "model":
        statement["provider_model_revision"] = "another-model"
    if fault == "tariff":
        statement["tariff_revision"] = "another-tariff"
    if fault == "missing_failure":
        receipts.clear()
    if fault == "usage":
        receipt["output_tokens"] = 6
    if fault == "price":
        receipt["billed_usd"] = "0.10012"
    if fault in ("orphan", "duplicate"):
        receipts.append({**receipt, "receipt": "other" if fault == "orphan" else "toy"})
    provider_bytes = json.dumps(statement).encode()
    digest = hashlib.sha256(provider_bytes).hexdigest()
    if fault != "unbound":
        data["provider_statement_sha256"] = digest
    if fault == "tamper":
        provider_bytes += b" "
    raw = json.dumps(data).encode()

    def analyze_fixture():
        return analyze(
            raw,
            hashlib.sha256(raw).hexdigest(),
            draws=2,
            provider_statement=None if fault == "absent" else provider_bytes,
        )

    if error:
        with pytest.raises(ValueError, match=error):
            analyze_fixture()
    else:
        assert analyze_fixture()["budget"]["reconciliation"] == dict(
            statement_sha256=digest, matched_attempts=1, observed_billed_usd="0.10011"
        )


def test_adverse_and_over_cap_inputs_are_retained():
    data = export()
    for user in data["users"]:
        user["gains"][0] = -abs(user["gains"][0])
    data["units"][0]["attempts"][0]["input_tokens"] = 4097
    report = run(data)
    assert report["approximate_joint_F4_efficacy_power"] == 0
    assert report["budget"]["cap_violations"] == 1
