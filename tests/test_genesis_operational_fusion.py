from __future__ import annotations

import pytest

from backend.evaluation.operational_fusion import (
    Window,
    family_distances,
    fit_reliability,
    fuse,
)
from scripts.predict_genesis_collective import predict
from scripts.qualify_genesis_collective import native_events


def test_unseen_system_and_absent_family_abstain_instead_of_becoming_negative():
    zero = Window("one", {"logs":{"rate":0.0}})
    observed = Window("two", {"logs":{"rate":1.0}})
    assert not family_distances(observed,[zero])
    assert all(x is None for x in fuse({},{}).values())
    assert family_distances(observed,[observed]) == {"logs":0.0}


def test_per_family_aggregation_and_shrinkage_do_not_multiply_derived_role_votes():
    f = {"metrics":0.8, "logs":0.2}
    weights = fit_reliability([({"metrics":0.0,"logs":0.0},{"metrics":1.0,"logs":0.0})])
    assert weights == {"logs":0.5,"metrics":2/3}
    assert fuse(f,weights)["mean"] == 0.5
    assert fuse(f,weights)["majority"] == 0.2
    assert 0.5 < fuse(f,weights)["reliable"] < 0.8
    with pytest.raises(ValueError,match="reliability"):
        fuse(f,{"logs":float("nan")})


def test_native_windows_are_right_open_and_cannot_admit_future_evidence():
    for ns in (-1,60_000_000_000):
        with pytest.raises(ValueError,match="outside"):
            native_events([{"time_ns":ns}])


def test_custodian_label_intake_rejects_a_held_window_before_fitting():
    with pytest.raises(ValueError,match="exact DEV"):
        predict({"blind":{"split":"held"}}, {}, [{"window_id":"blind","incident":True}])
