import numpy as np
import pytest

from backend.investigator.low_obs_rca import (
    fuse_low_obs_evidence,
    invert_path_delays,
    score_callee_edge_tomography,
)


def test_unobserved_routes_retain_the_entire_equivalence_class():
    nodes = [str(i) for i in range(8)]
    answer = fuse_low_obs_evidence(nodes)
    assert set(answer.ambiguous_top_set) == set(nodes)
    assert set(answer.evidence_provenance.values()) == {"INSUFFICIENT"}
    fit = invert_path_delays(np.array([[1, 1, 0], [0, 0, 1], [1, 1, 0]]), [10, 0, 9])
    assert set(fit) == {0, 1} and fit[0] == fit[1]


def test_tomography_must_remove_shared_caller_inflation():
    rows = [
        ("a", s, v, False, phase)
        for s in ("b", "c", "d")
        for v, phase in [(1, False)] * 4 + [(10, True)] * 4
    ]
    assert not score_callee_edge_tomography(rows)
    rows += [("a", "b", 100, False, True)] * 5
    assert set(score_callee_edge_tomography(rows)) == {"b"}


@pytest.mark.parametrize(
    "matrix,y",
    [([[1, 0]], [1, 2]), ([[1, np.nan]], [1]), ([[0, -1]], [1]), ([[1, 1]], [np.inf])],
)
def test_invalid_route_evidence(matrix, y):
    with pytest.raises(ValueError):
        invert_path_delays(matrix, y)


def test_dependent_modalities_do_not_count_duplicates():
    from scripts.genesis18_enterprise_rcaeval import orthogonal

    metric = np.array([0.0, 1.0, 2.0, 3.0])
    assert np.max(np.abs(orthogonal(metric, metric))) < 1e-9
    assert np.max(np.abs(orthogonal(metric, np.zeros_like(metric)))) == 0
    new = np.array([0.0, 0.0, 4.0, 0.0])
    assert orthogonal(metric, new).argmax() == 2


def test_step_representation_ignores_names_and_keeps_the_candidate_set():
    from scripts.genesis18_enterprise import signatures

    inputs = {
        ("left", "k"): ([1] * 10, [1, 2, 1]),
        ("right", "k"): ([2] * 10, [20, 19, 20]),
    }
    values = signatures(inputs, ["left", "right", "unmeasured"])
    renamed = signatures(
        {("x" if a == "left" else "y", "new"): v for (a, _), v in inputs.items()},
        ["y", "x", "missing"],
    )
    assert set(values) == {"left", "right", "unmeasured"}
    np.testing.assert_allclose(values["left"][0], renamed["x"][0])
    assert values["right"][1] > values["left"][1]
    assert not np.any(values["unmeasured"][0])


def test_budget_and_missing_truth_do_not_shrink_denominator():
    from scripts.genesis18_enterprise import rank, split

    roster = [
        {"time": t, "label": label}
        for t, label in [(2, "a"), (1, "unobserved"), (3, "a"), (4, "b")]
    ]
    train, test = split(roster, 2)
    assert len(train) == len(test) == 2 and train[0]["label"] == "unobserved"
    assert rank(["x", "y"], "z") == np.inf
    with pytest.raises(ValueError):
        split(roster, 5)


def test_unsupported_rank_cannot_certify_a_source():
    with pytest.raises(ValueError):
        fuse_low_obs_evidence(["a"], peer_peak_scores={"a": np.nan})
    with pytest.raises(ValueError):
        fuse_low_obs_evidence(["a"], w_peak=-1)
    answer = fuse_low_obs_evidence(
        ["a", "b"], peer_peak_scores={"a": 0.9}, tomography_scores={"b": 4}, w_peak=0
    )
    assert answer.evidence_provenance == {
        "a": "INSUFFICIENT",
        "b": "INFERRED_FROM_CALLER_EDGE",
    }
    assert answer.ranking == ("b", "a")


def test_route_aliases_keep_rivals_when_symptoms_disagree():
    from scripts.genesis18_enterprise_network import localize

    values = localize(
        np.array([[1.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
        np.array([10.0, 0.0]),
        np.array([1.0, 0.0, 0.0]),
    )
    assert values["joint"][1] == values["profile"][1] == {0, 1}


def test_private_snapshot_denies_unrecognized_classes():
    import io

    from scripts.genesis18_enterprise import _Snapshot

    with pytest.raises(ValueError):
        _Snapshot(io.BytesIO()).find_class("builtins", "map")


def test_operational_contrast_needs_joint_drain_and_reconnect():
    from scripts.genesis18_enterprise import flow_contrast

    series = {
        ("caller", "session_count"): ([100.0] * 8, [1.0] * 4),
        ("callee", "connected"): ([40.0] * 8, [1.0] * 4),
        ("callee", "login_attempts"): ([0.0] * 8, [4.0] * 4),
        ("worker", "cpu_used"): ([0.0] * 8, [20.0] * 4),
    }
    scores = flow_contrast(series, ["caller", "callee", "worker", "unknown"])
    assert (
        scores["callee"] > scores["worker"] > scores["caller"] == scores["unknown"] == 0
    )


def test_ties_and_empty_candidates_never_count_as_unique():
    from scripts.genesis18_enterprise import audit

    assert audit(
        [
            {"flow": {}, "label": "x"},
            {"flow": {"x": 0.0}, "label": "x"},
            {"flow": {"x": 1.0, "y": 1.0}, "label": "x"},
            {"flow": {"x": 1.0, "y": 0.0}, "label": "x"},
        ]
    ) == {"n": 4, "tied_or_zero": 3, "zero": 2, "unique_correct": 1}


def test_training_interval_must_end_before_the_first_evaluation_reference():
    from scripts.genesis18_enterprise import eligible

    rows = [{"time": t} for t in (0, 1, 2, 1800, 2401)]
    assert eligible(rows, [{"time": 2401}]) == [{"time": 0}]
    assert eligible([], [{"time": 10}]) == []


def test_one_incident_without_observable_candidates_is_still_a_miss():
    from scripts.genesis18_enterprise import fit_predict

    train = [{"features": {"x": [0.0], "y": [1.0]}, "label": "x"}]
    assert fit_predict(train, [{"features": {}}], "features") == [[]]
