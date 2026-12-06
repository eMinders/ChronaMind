"""All records are invented counts, including the independent synthetic rosters."""

import pytest

from evaluation.pilot.w5_design_rehearsal import far_limit
from evaluation.pilot.w5_gate_analysis import (
    ARMS,
    NOISE,
    PClusterRecord,
    ScenarioArm,
    UArmRecord,
    analyze_g5,
    analyze_g5b,
    stratified_far_limit,
)


def scenario(i):
    true = ScenarioArm(
        slots=("verified_true", "unused", "duplicate", "unqualified"),
        refutations=(True, True, True),
        flip=True,
        recovery_or_retirement=True,
    )
    empty = true.model_copy(update={"slots": ("unused",) * 4})
    return PClusterRecord(
        cluster_id=str(i),
        register_id="toy",
        noise="clear",
        proposed=true if i < 510 else empty,
        freeform=true.model_copy(update={"slots": ("verified_false",) * 4}) if i < 10 or i == 510 else empty,
        base_rate_null_passed=True,
        block_permuted_null_passed=True,
        negative_control_passed=True,
        lifetime_passed=True,
        dependence_passed=True,
    )


def p_report(rows):
    return analyze_g5([str(i) for i in range(len(rows))], rows, iid_scenarios=True, sign_exchangeable=True)


def test_g5_all_joint_statuses_and_cp_bounds():
    rows = [scenario(i) for i in range(512)]
    r = p_report(rows)
    assert r["joint_admission"] == dict(both=10, P_only=500, X_only=1, neither=1)
    assert r["undefined_pairs"] == 502
    assert r["paired_precision"]["sign_flip"]["n_positive"] == 10
    assert r["F3_adjusted"]["S9"] == 5 * 2 / 1024
    far = r["candidate_far"]
    assert far["estimate"] == far["incidence"] == 0
    assert 0 < far["incidence_upper"] < far["ratio_upper"] < 0.05
    assert r["decision"]["statistical_success"] and not r["decision"]["release_authorized"]
    cell = next(item for item in r["stratum_metrics"] if item["arm"] == "P")
    assert cell["numerator"] == 510 and cell["denominator"] == 510 and cell["missing"] == 0
    rows[0] = rows[0].model_copy(
        update={
            "proposed": rows[0].proposed.model_copy(
                update={"refutations": (True, False, True), "slots": ("verified_false",) * 4}
            )
        }
    )
    r = p_report(rows)
    assert r["candidate_far"]["estimate"] == 4 / 513
    assert r["candidate_far"]["incidence"] == 1 / 512
    assert r["decision"]["status"] == "adverse"
    assert "refutation_2" in r["decision"]["adverse"]


def test_iid_design_sensitivities_at_the_candidate_far_ceiling():
    assert far_limit(0, 512, 512) == pytest.approx(0.034382, abs=1e-6)
    assert far_limit(1, 512, 512) == pytest.approx(0.050016, abs=1e-6)
    assert far_limit(0, 410, 512) == pytest.approx(0.044966, abs=1e-6)
    assert far_limit(0, 1024, 1024) == pytest.approx(0.017154, abs=1e-6)


def test_g5_no_admissions_and_invalid_grid():
    empty = scenario(511).model_copy(update={"cluster_id": "0"})
    r = p_report([empty])
    assert r["paired_precision"] is r["candidate_far"]["ratio_upper"] is None
    for cell in r["stratum_metrics"]:
        assert cell["executed_scenarios"] == cell["scheduled"] == 1
        assert cell["denominator"] == 0 and cell["missing"] == 1 and cell["value"] is None
    assert r["decision"]["status"] == "inconclusive"
    with pytest.raises(ValueError, match="scenario_grid"):
        analyze_g5(["0", "1"], [empty, empty], iid_scenarios=True, sign_exchangeable=True)
    with pytest.raises(ValueError):
        ScenarioArm.model_validate({**empty.proposed.model_dump(), "slots": ("unused",) * 5})


def user_grid():
    users = [f"toy-{i}" for i in range(10)]
    rows = []
    for u in users:
        for n in NOISE:
            for a in ARMS:
                budget = int(a[2:]) if a.startswith("P-") else 0
                rows.append(
                    UArmRecord(
                        user_id=u,
                        noise=n,
                        arm=a,
                        form_scheduled=20,
                        form_correct=5 + budget,
                        form_exposures=budget,
                        recommendation_scheduled=20,
                        accepted=10 if a == "P-10" else 5,
                        offered_category_counts={"toy-a": 10, "toy-b": 5},
                        recommendation_abstentions=5,
                        support_scheduled=20,
                        support_correct=10 if a == "P-10" else 3,
                        support_abstentions=2,
                        personalizing_actions=budget,
                        stale_actions=0,
                        dissent_targeted=True,
                        reflection_rederived=(a == "X-nosticky", False, False, False, False, False, False),
                        lift_evidence=False,
                    )
                )
    return users, rows


def test_g5b_whole_users_and_controls():
    users, rows = user_grid()
    report = analyze_g5b(users, rows, sign_exchangeable=True)
    assert report["decision"]["statistical_success"] and not report["decision"]["release_authorized"]
    assert report["F4_adjusted"]["S14"] == report["F4_adjusted"]["S15"] == 6 * 2 / 1024
    assert report["components"]["form_nomodel"]["sign_flip"]["n_clusters"] == 10
    assert report["UM10"]["P-5/P-0"]["mean_exposure_gain"] == 5
    assert report["UM10"]["P-5/P-0"]["utility"]["interval"]["low"] == 0.25
    assert report["stale_contrast"]["interval"]["high"] == 0
    metric = report["per_noise_metrics"]["consistent"]["toy-0/P-10"]
    assert metric["UM5"] == {"numerator": 15, "denominator": 20, "missing": 0, "value": 0.75}
    assert metric["UM5_conditional"]["missing"] == 1
    assert metric["UM10"]["missing"] == 1
    assert report["unavailable_metrics"]
    # Only the change level fails. Preserve its identity through the paired analysis.
    for i, r in enumerate(rows):
        if r.noise != "change":
            continue
        if r.arm == "X-nosticky":
            rows[i] = r.model_copy(update={"reflection_rederived": (False,) * 7})
        if r.arm == "P-10":
            rows[i] = r.model_copy(update={"stale_actions": 3, "offered_category_counts": {"only": 15}})
        if r.arm == "X-static":
            rows[i] = r.model_copy(update={"form_correct": 15})
    report = analyze_g5b(users, rows, sign_exchangeable=True)
    assert set(report["decision"]["adverse"]) == {"UM8/change/X-nosticky", "UM4", "diversity"}
    assert report["stale_contrast"]["interval"]["high"] == 0.3
    assert report["components"]["form_static"]["estimate"] == pytest.approx(1 / 3)


def test_g5b_invalid_grids_undefined_rates_and_intersection():
    users, rows = user_grid()
    with pytest.raises(ValueError, match="trace_metric_grid"):
        analyze_g5b(users, rows, sign_exchangeable=True, trace_metrics={})
    with pytest.raises(ValueError, match="user_noise_arm_grid"):
        analyze_g5b(users, rows[21:], sign_exchangeable=True)
    with pytest.raises(ValueError, match="user_noise_arm_grid"):
        analyze_g5b(users, [*rows[:-1], rows[0]], sign_exchangeable=True)
    for i, r in enumerate(rows):
        if r.arm == "X-static":
            rows[i] = r.model_copy(update={"form_correct": 15})
        if r.arm == "P-10" and r.user_id == users[0] and r.noise == "change":
            rows[i] = r.model_copy(update={"form_exposures": 0, "personalizing_actions": 0})
    report = analyze_g5b(users, rows, sign_exchangeable=True)
    assert report["F4_raw"]["S14"] == 1
    assert report["decision"]["adverse"] == ["F4"]
    assert report["decision"]["undefined"] == ["UM4"]
    assert report["stale_defined"] == 9 and report["stale_contrast"] is None


@pytest.mark.parametrize(
    "control", ["base_rate_null", "block_permuted_null", "negative_control", "lifetime", "dependence"]
)
def test_control_failure_survives_successful_primary(control):
    rows = [scenario(i) for i in range(512)]
    rows[-1] = rows[-1].model_copy(update={f"{control}_passed": False})
    decision = p_report(rows)["decision"]
    assert decision["adverse"] == [control]
    assert decision["conditions"]["paired_precision"]


def test_um10_requires_both_exposure_and_utility_gain():
    users, rows = user_grid()
    for i, r in enumerate(rows):
        if r.arm == "P-5":
            rows[i] = r.model_copy(update={"form_exposures": 0, "form_correct": 15})
    report = analyze_g5b(users, rows, sign_exchangeable=True)
    assert report["decision"]["adverse"] == ["UM10/P-5/P-0", "UM10/P-10/P-5"]
    assert report["decision"]["conditions"]["F4"]
    assert report["UM10"]["P-5/P-0"]["mean_exposure_gain"] == 0
    assert report["UM10"]["P-10/P-5"]["utility"]["interval"]["low"] == 0


def test_stratified_far_limit_bounds_fixed_quota_designs_and_analyze_g5_keeps_non_iid_inconclusive():
    # Invented fixed-quota design: 8 equal-weight strata x 48 scenarios, 0/48 affected, 48/48 admitting.
    inc_upper, ratio_upper = stratified_far_limit([(0, 48, 48)] * 8)
    assert inc_upper is not None and ratio_upper is not None
    assert inc_upper == pytest.approx(1 - (0.025 / 8) ** (1 / 48), abs=1e-12)
    assert ratio_upper == pytest.approx(4 * ((0.0125 / 8) ** (-1 / 48) - 1), abs=1e-12)
    assert ratio_upper > 0.05

    # First crossing for this construction at zero affected and all admitting.
    _, large_ratio = stratified_far_limit([(0, 521, 521)] * 8)
    assert large_ratio is not None and large_ratio <= 0.05
    _, below_threshold = stratified_far_limit([(0, 520, 520)] * 8)
    assert below_threshold is not None and below_threshold > 0.05

    # analyze_g5 with iid_scenarios=False leaves IID ratio_upper None (inconclusive)
    # while attaching stratified diagnostics.
    rows = [
        scenario(i).model_copy(update={"register_id": f"r{i % 4}", "noise": "clean" if i % 8 < 4 else "noisy"})
        for i in range(384)
    ]
    weights = {(f"r{i}", noise): 1 / 8 for i in range(4) for noise in ("clean", "noisy")}
    report = analyze_g5(
        [str(i) for i in range(384)], rows, iid_scenarios=False, sign_exchangeable=True, stratum_weights=weights
    )
    assert report["candidate_far"]["ratio_upper"] is None
    assert report["candidate_far"]["incidence_upper"] is None
    assert report["decision"]["status"] == "inconclusive"
    assert "candidate_far" in report["decision"]["undefined"]
    strat = report["candidate_far"]["stratified_bonferroni"]
    assert strat["strata"] == 8 and strat["ratio_upper"] == ratio_upper

    with pytest.raises(ValueError, match="empty_strata_counts"):
        stratified_far_limit([])
    with pytest.raises(ValueError, match="stratum_weights_must_sum_to_one"):
        stratified_far_limit([(0, 10, 10), (0, 10, 10)], weights=[0.2, 0.2])
    with pytest.raises(ValueError, match="invalid_stratum_counts"):
        stratified_far_limit([(5, 4, 10)])


def test_stratified_far_requires_a_defined_population_and_valid_binomial_counts():
    rows = [scenario(0)]
    assert (
        analyze_g5(["0"], rows, iid_scenarios=False, sign_exchangeable=True)["candidate_far"]["stratified_bonferroni"]
        is None
    )
    with pytest.raises(ValueError, match="far_strata"):
        analyze_g5(
            ["0"],
            rows,
            stratum_weights={("toy", "clear"): 0.5, ("toy", "rain"): 0.5},
            iid_scenarios=False,
            sign_exchangeable=True,
        )
    with pytest.raises(ValueError, match="invalid_stratum_weights"):
        stratified_far_limit([(0, 1, 1)], weights=[float("nan")])
    with pytest.raises(ValueError, match="invalid_stratum_counts"):
        stratified_far_limit([(0, 1.5, 2)])  # pyright: ignore[reportArgumentType]
    assert stratified_far_limit([(0, 0, 10)])[1] is None


def test_stratified_far_targets_mixture_of_expected_counts_with_unequal_weights():
    incidence, ratio = stratified_far_limit([(0, 100, 100), (0, 0, 1000)], weights=[0.2, 0.8])
    expected_incidence = 0.2 * (1 - 0.0125**0.01) + 0.8 * (1 - 0.0125**0.001)
    assert incidence == pytest.approx(expected_incidence)
    expected_upper = 0.2 * (1 - 0.00625**0.01) + 0.8 * (1 - 0.00625**0.001)
    assert ratio == pytest.approx(4 * expected_upper / (0.2 * 0.00625**0.01))
