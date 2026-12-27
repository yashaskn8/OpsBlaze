import pytest

from backend.evaluation.exemplar_log_detector import ContrastiveExemplars, LogObservation


def test_supervised_evidence_is_context_sensitive_and_duplicate_stable():
    clean = LogObservation("WARN", "disk", "routine calibration complete")
    error = LogObservation("WARN", "disk", "controller integrity fault")
    for analyzer in ("word", "char_wb"):
        model = ContrastiveExemplars(analyzer)
        model.fit([clean, error, clean], [0, 1, 0])
        scores = model.scores([clean, error, clean])
        assert scores[0] == scores[2] < 0 < scores[1]
        with pytest.raises(ValueError):
            model.fit([clean], [0])


def test_fusion_selection_is_independent_of_future_evaluation_annotations(tmp_path):
    import csv
    from scripts.run_omega_xiii_bgl_fusion import evaluate

    def replay(name, reverse_last):
        path = tmp_path / name
        with path.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["Timestamp", "Level", "Component", "Content", "Label"])
            w.writeheader()
            for i in range(40):
                warning = i % 2 == 1
                label = not warning if (reverse_last and i >= 28) else warning
                w.writerow({"Timestamp": i * 300, "Level": "WARN", "Component": "controller",
                            "Content": "integrity fault" if warning else "calibration complete",
                            "Label": "ALERT" if label else "-"})
        return evaluate(path)

    first = replay("first.csv", False)
    changed = replay("changed.csv", True)
    assert first["selected"] == changed["selected"]
    assert first["validation_candidates"] == changed["validation_candidates"]
    assert first["evaluation"] != changed["evaluation"]
