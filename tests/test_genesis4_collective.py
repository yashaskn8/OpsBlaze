from dataclasses import replace
from datetime import UTC, datetime

import pytest

from scripts.genesis4_collective import Observation, Window, fit, native_comparisons


def window(v):
    return Window(3, tuple(
        Observation(f"{f}-{t}", f, f, f, t, v * t, 0, 1, "ms")
        for f in ("metrics", "traces") for t in (1, 2, 3)
    ))


@pytest.fixture(scope="module")
def model():
    return fit([window(x) for _ in range(4) for x in (0, 2)], [0, 1] * 4,
               [g for g in range(4) for _ in (0, 1)])


def test_score_controls_and_exact_flattening(model):
    a, b = model.score(window(0)), model.score(window(2))
    assert b["collective"] > a["collective"]
    assert b["matched_single"] == pytest.approx(b["collective"], abs=1e-12)
    for key in ("mean", "max_family", "best_individual", "pooled_single",
                "without_role:change", "without_family:metrics", "family:traces"):
        assert 0 <= b[key] <= 1


def test_no_evidence_and_late_arrival(model):
    w = window(1)
    late = tuple(replace(r, ref="late" + r.ref, value=1000, available_at=4)
                 for r in w.observations)
    assert model.score(w) == model.score(replace(w, observations=w.observations + late))
    assert all(x is None for x in model.score(replace(w, observations=late)).values())
    missing = replace(w, observations=tuple(replace(r, value=None) for r in w.observations))
    assert model.score(missing)["collective"] is None
    assert model.explain(missing)["observations"][0]["value"] is None


def test_reference_replay_conflict_and_fitted_family_ablation(model):
    w = window(2)
    r = w.observations[0]
    assert model.score(w) == model.score(replace(w, observations=w.observations + (r,)))
    with pytest.raises(ValueError, match="reference"):
        model.score(replace(w, observations=w.observations + (replace(r, value=-10),)))
    changed = replace(w, observations=tuple(replace(r, value=-30) if r.family == "metrics"
                                            else r for r in w.observations))
    assert model.score(w)["without_family:metrics"] == model.score(changed)["without_family:metrics"]


def test_preserve_sign_uncertainty_lineage_and_policy(model):
    w = window(-1)
    info = model.explain(w)
    assert info["observations"][0]["signed_standardized"] < 0
    assert info["observations"][0]["unit"] == "ms"
    assert info["effect_authorized"] is False
    assert len(info["competing_explanations"]) >= 2
    assert info["lineage_count"] == 2
    aliases = replace(w, observations=tuple(replace(r, dependency="shared") for r in w.observations))
    assert model.explain(aliases)["lineage_count"] == 1
    assert model.explain(aliases)["independent_pair_strength"] == 0
    assert info["independent_pair_strength"] > 0
    noisy = replace(w, observations=tuple(replace(r, uncertainty=20) for r in w.observations))
    assert model.explain(noisy)["independent_pair_strength"] < info["independent_pair_strength"]


def test_inadequate_development_groups():
    with pytest.raises(ValueError, match="group"):
        fit([window(0), window(2)], [0, 1], ["same", "same"])


def test_native_profiles_execute_and_keep_typed_outcomes():
    arms = native_comparisons([], datetime(2020, 1, 1, tzinfo=UTC))
    assert set(arms) == {"core12", "extended19", "evidence_graph"}
    assert len(arms["core12"]["roles"]) == 12 and len(arms["extended19"]["roles"]) == 19
    assert arms["evidence_graph"]["assets"] == []
    assert all(v["effect_authorized"] is False for v in arms.values())
