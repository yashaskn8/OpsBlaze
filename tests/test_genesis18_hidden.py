import json

import numpy as np

from scripts.genesis18_hidden import DOC, without_path
from scripts.genesis18_hidden_guard import challenge_edges, twins
from scripts.genesis18_redteam import audit_graph, reconstruct


def test_post_sensor_filter_and_persistent_machine_do_not_have_the_same_children():
    # One input pulse at t=0. State persistence reaches the child, recorder
    # persistence only changes the samples of the measured machine.
    x = np.zeros((8, 4))
    x[0, 1] = 1
    f = (x, np.zeros(4), [(1, 2, 1, 1), (2, 3, 1, 1)], np.arange(1, 4))
    sensor, edges = reconstruct(f, memory="sensor")
    state, truth = reconstruct(f, memory="state")
    assert edges == truth == {(0, 1, 1), (1, 2, 1)}
    np.testing.assert_array_equal(sensor[:, 1], state[:, 1])
    assert state[3, 2] == 0.6 and sensor[3, 2] == 0


def test_cut_changes_only_simulated_path_and_its_descendants():
    x = np.arange(36.0, dtype=float).reshape(9, 4)
    prev = x.copy()
    y = without_path(x, [(0, 1, 1, 2), (0, 2, 2, 0.5), (1, 3, 3, -1)], 1)
    np.testing.assert_array_equal(prev, x)
    np.testing.assert_array_equal(x[:, [0, 2]], y[:, [0, 2]])
    np.testing.assert_array_equal(y[4:, 3], x[4:, 3] + 2 * x[:-4, 0])


def test_observational_twins_have_opposite_intervention_response():
    obs, alt, response, null = twins(431)
    np.testing.assert_allclose(obs, alt, atol=1e-12)
    assert response > 0 and null == 0


def test_guard_cannot_find_a_hidden_identity_from_unobserved_data():
    x = np.full((220, 3), np.nan)
    assert not challenge_edges(x, {(0, 1, 2)})
    assert not challenge_edges(x[:25], {(2, 1, 2)})
    assert not challenge_edges(np.ones((200, 4)), {(0, 1, 2)})


def test_true_graph_is_rejected_when_target_equation_omits_its_memory():
    raw = np.random.default_rng(22).standard_normal((720, 4))
    f = (raw, np.zeros(4), [(1, 2, 1, 0.9), (2, 3, 1, 0.7)], np.arange(1, 4))
    x, truth = reconstruct(f, memory="state")
    before = x.copy()
    result = audit_graph(x, truth, target=1)
    assert result["target_removed"] == 1
    assert result["target_removed_after_inverse"] == 0
    np.testing.assert_array_equal(x, before)
    clean, edges = reconstruct(f)
    assert edges == truth
    assert not audit_graph(clean, edges)["systems_flagged"]


def test_every_withheld_link_and_failed_system_remain_in_published_totals():
    audit = json.loads((DOC / "redteam.json").read_text())
    panel = json.loads((DOC / "hidden_guard.json").read_text())
    assert audit["original_inputs_sha256"] == panel["input_sha256"]
    assert audit["original_predictions_sha256"] == panel["prediction_sha256"]
    combined = np.zeros((2, 3), dtype=int)
    for name, cases in audit["cases"].items():
        before, after, removed_false, removed_true, extra, missed = np.array(cases).T
        assert len(cases) == panel["panels"][name]["n"]
        np.testing.assert_array_equal(before, (extra + removed_false + missed) == 0)
        np.testing.assert_array_equal(after, (extra + missed + removed_true) == 0)
        scores = panel["panels"][name]["scores"]
        totals = [
            [sum(before), sum(extra + removed_false), sum(missed)],
            [sum(after), sum(extra), sum(missed + removed_true)],
        ]
        assert totals == [scores["base"][:3], scores["guard"][:3]]
        if name != "historical":
            combined += totals
    pooled = panel["panels"]["all_new"]["scores"]
    np.testing.assert_array_equal(combined, [pooled["base"][:3], pooled["guard"][:3]])
