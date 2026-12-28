import pytest

from backend.evaluation.exemplar_log_detector import (
    ContrastiveExemplars,
    LogObservation,
)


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
            w = csv.DictWriter(
                f, fieldnames=["Timestamp", "Level", "Component", "Content", "Label"]
            )
            w.writeheader()
            for i in range(40):
                warning = i % 2 == 1
                label = not warning if (reverse_last and i >= 28) else warning
                w.writerow(
                    {
                        "Timestamp": i * 300,
                        "Level": "WARN",
                        "Component": "controller",
                        "Content": "integrity fault"
                        if warning
                        else "calibration complete",
                        "Label": "ALERT" if label else "-",
                    }
                )
        return evaluate(path)

    first = replay("first.csv", False)
    changed = replay("changed.csv", True)
    assert first["selected"] == changed["selected"]
    assert first["validation_candidates"] == changed["validation_candidates"]
    assert first["evaluation"] != changed["evaluation"]


def test_large_replay_cutoff_preserves_ties_and_rejects_false_positive_budget():
    import numpy as np

    from scripts.run_omega_xiii_full_bgl import constrained_cut

    truth = np.array([1, 1, 0, 0])
    scores = np.array([0.8, 0.6, 0.6, 0.4])
    assert constrained_cut(truth, scores) == 0.8
    # Tied, indistinguishable positive/negative must be accepted or rejected together.
    assert constrained_cut(np.array([1, 0]), np.array([0.5, 0.5])) > 0.5


def test_large_replay_lexical_fallback_uses_only_analyzed_development_pairs():
    from scripts.run_omega_xiii_full_bgl import line_channels

    data = [
        ("network fault", 1, 300),
        ("device restarted", 1, 11),
        ("network healthy", 0, 200),
        ("device reporting", 0, 9),
    ]
    queries = ["network fault", "network healthy", "not in training"]
    scores, meta = line_channels(data, queries)
    assert meta["annotated_development_rows"] == 520
    assert scores["network fault"][1] > 0.99
    assert scores["network healthy"][1] < 0.01
    assert scores["not in training"][0] == scores["not in training"][1]


def test_signature_fit_rejects_missing_classes_or_nonpositive_counts():
    import pytest

    from backend.evaluation.supervised_log_signatures import SupervisedLogSignatures

    for rows in [
        [("one category", 0, 2)],
        [("network failure", 1, -3), ("normal", 0, 100)],
        [("network failure", 1, 1.5), ("normal", 0, 100)],
    ]:
        with pytest.raises(ValueError):
            SupervisedLogSignatures.fit(rows)
