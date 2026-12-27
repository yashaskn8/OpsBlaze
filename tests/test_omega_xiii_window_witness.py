import pytest

from backend.evaluation.window_witness import WindowWitness


def test_weak_labels_and_bounded_inference_work_without_lines_being_annotated():
    bags = [
        ["ok event", "disk healthy"],
        ["ok event"],
        ["ok event", "cache stable"],
        ["clock event", "disk error"],
        ["disk error"],
    ]
    labels = [0, 0, 0, 1, 1]
    model = WindowWitness.fit(bags, labels)
    scores = model.windows(
        [["disk error"], ["ok event"], [], ["ok event", "disk error"]]
    )
    assert scores[0] > scores[1] and scores[2] == 0 and scores[3] == scores[0]
    assert model.windows([["disk error", "disk error"]])[0] == scores[0]
    with pytest.raises(ValueError):
        WindowWitness.fit([["ok event"]], [0])


def test_validation_refuses_unaffordable_recall():
    import numpy as np

    from scripts.run_omega_xiii_bgl_development_witness import choices
    from scripts.run_omega_xiii_full_bgl import counts

    labels = np.array([1, 0, 1, 0])
    incumbent = counts(labels, np.array([True, False, True, False]))
    scores = np.array([0.99, 0.85, 0.55, 0.01])
    assert choices(labels, scores, incumbent) is None


def test_validation_returns_an_inclusive_tie_without_splitting_the_score():
    import numpy as np

    from scripts.run_omega_xiii_bgl_development_witness import choices
    from scripts.run_omega_xiii_full_bgl import counts

    labels = np.array([1, 0, 1, 0])
    incumbent = counts(labels, np.array([True, True, False, False]))
    scores = np.array([0.8, 0.2, 0.8, 0.1])
    threshold, measured = choices(labels, scores, incumbent)
    assert threshold == 0.8
    assert measured == counts(labels, scores >= threshold)
    assert (measured["tp"], measured["fp"]) == (2, 0)


def test_wrong_cohort_rejected_before_any_retraining():
    from scripts.run_omega_xiii_bgl_development_witness import evaluate

    with pytest.raises(ValueError, match="cohort"):
        evaluate([{"id": "unrelated"}] * 7247)


def test_prefix_never_parses_later_cases_or_annotation_tables():
    from io import StringIO

    from scripts.run_omega_xiii_bgl_development_witness import aggregate_prefix

    prefix = '{"schema":1,"buckets":[{"id":1}, {"id":2}'
    # Even deliberately undecodable trailing text cannot enter the prefix data.
    assert aggregate_prefix(StringIO(prefix + ",OUTER"), 2) == [{"id": 1}, {"id": 2}]
    with pytest.raises(ValueError, match="incomplete"):
        aggregate_prefix(StringIO(prefix + ", {"), 3)
    with pytest.raises(ValueError, match="separator"):
        aggregate_prefix(StringIO(prefix + "]"), 3)
    with pytest.raises(ValueError, match="format"):
        aggregate_prefix(StringIO('{"line_labels": []}'), 1)
