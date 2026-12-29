"""Independent grader checks use only synthetic development seeds and the old method."""

import numpy as np
import pytest

from scripts import genesis3_sparse_grade as grade


@pytest.mark.parametrize("family", grade.PLAN["families"])
def test_paired_blocks_and_hidden_second_root(family):
    trials = dict(grade.cases(family, np.random.default_rng(247)))
    assert list(trials) == grade.PLAN["arms"]
    fit, cal, clean, graphs, _ = trials["null"]
    assert fit.shape == (512, 8) and cal.shape == (39, 24, 8)
    assert not np.shares_memory(fit, cal)
    assert len(graphs) == (2 if family == "orientation" else 1)
    for arm, (train, ref, observed, alternatives, changed) in trials.items():
        assert train is fit and ref is cal and alternatives == graphs
        assert observed.shape == (24, 8) and np.isfinite(observed).all()
        assert not any(a.flags.writeable for a in (train, ref, observed))
        assert len(changed) == (0 if arm == "null" else 2 if arm in grade.PLAN["two_faults"] else 1)
        if arm != "null":
            assert not np.shares_memory(observed, clean)
            assert not np.shares_memory(observed, ref)
    *_, biased, _, first = trials["bias"]
    *_, cancelled, _, both = trials["cancellation"]
    assert first < both
    second = next(iter(both - first))
    assert not np.allclose(biased[:, second], clean[:, second])
    np.testing.assert_allclose(cancelled[:, second], clean[:, second], atol=1e-12)
    late = trials["late_burst"][2]
    np.testing.assert_array_equal(late[:12], clean[:12])
    assert np.all(late[12:] != clean[12:], axis=0).sum() >= 2


def test_every_decision_counted_and_paired_whole_graph_intervals():
    result = grade.evaluate(grade.old.genesis3_mechanism.localize, seed=4021, reps=1)
    scores = result["scores"]
    assert not result["consistent_superiority"]
    assert scores["all"]["candidate"] == scores["all"]["original"]
    for method in grade.METHODS:
        assert result["costs"][method]["calls"] == scores["all"][method]["n"] == 36
        assert scores["two"][method]["n"] == 18
        assert scores["two"][method]["tp"] + scores["two"][method]["fn"] == 36
        assert scores["null"][method]["tp"] + scores["null"][method]["fn"] == 0
        cells = [row[method] for group in result["cells"].values() for row in group.values()]
        assert len(cells) == 36 and all(cell["n"] == 1 for cell in cells)
        for key in ("tp", "fp", "fn", "family_errors", "ambiguous_nodes"):
            assert sum(cell[key] for cell in cells) == scores["all"][method][key]
        null = scores["null"][method]["family_error"]
        assert result["null_95"][method]["absolute"] == pytest.approx([null, null])
        if method != "candidate":
            for pool in ("all", "two"):
                for metric in ("exact", "micro_f1"):
                    delta = scores[pool]["candidate"][metric] - scores[pool][method][metric]
                    assert result["paired_95"][pool][method][metric] == pytest.approx([delta, delta])


def test_reject_protocol_drift_before_candidate_access(monkeypatch):
    monkeypatch.setattr(grade, "PROTOCOL_PIN", "0" * 64)
    with pytest.raises(ValueError, match="protocol"):
        grade.run("0" * 64)
