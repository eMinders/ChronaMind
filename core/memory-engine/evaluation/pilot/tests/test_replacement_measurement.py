from evaluation.pilot.replacement_measurement import run


def test_redesigned_protocol_is_deterministic_and_complete() -> None:
    first = run()
    second = run()

    assert first == second
    assert first["protocol"] == "PDP-1"
    assert first["evidence_class"] == "synthetic_development_measurement"
    assert len(first["observations"]) == 50
    assert len(first["paired_outputs"]) == 50
    assert set(first["measurements"]) == {"D-09", "D-10", "D-11", "D-12", "D-13", "D-14", "D-21", "D-22"}
    assert first["measurements"]["D-09"]["selected"] in {512, 1024, 2048}
    assert first["measurements"]["D-10"]["selected_k"] in {3, 5, 10}
    assert first["measurements"]["D-13"]["pilot_passed"] is True
    assert first["measurements"]["D-21"]["included"] is False
    assert first["measurements"]["D-22"]["replacement"] == "local_history_replay"


def test_redesigned_protocol_changes_with_seed_without_external_inputs() -> None:
    first = run(42)
    second = run(43)

    assert first["source_sha256"] != second["source_sha256"]
    assert first["paired_outputs_sha256"] != second["paired_outputs_sha256"]
