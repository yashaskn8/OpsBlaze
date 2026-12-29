"""Scientific invariants, not field-accuracy tests."""
import io
import math
import unittest
from datetime import datetime, timezone

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from scripts.genesis5_enterprise import Panels, diagnose, effect, project, score_panels, token_for, typed_status


def array(x, y):
    return np.array([x] * 12 + [x] * 6 + [y] * 6, dtype=float)


def test_matched_arms_separate_shared_gauge_shift_and_op_mixture():
    rows = {(name, "gauge", "memory"): array(0, 10) for name in ("a", "b", "c", "d", "e")}
    rows.update({("a", "op", "slow"): array(20, 20), ("a", "duration", ""): array(2, 20),
                 ("e", "gauge", "saturation"): array(0, 10)})
    normal = diagnose(rows)
    post = diagnose(rows, query=slice(18, 24))
    assert normal["candidate"]["ranking"] == []
    assert post["raw_max"]["tied_top"] == 5
    assert post["candidate"]["selected"] == ["e"]
    assert post["candidate"]["ranking"][0] == "e"


def test_opposite_signs_do_not_cancel_direct_evidence():
    rows = {(s, "gauge", "level"): array(10, 50 if s != "owner" else 1)
            for s in ("a", "b", "c", "d", "owner")}
    result = diagnose(rows, query=slice(18, 24))
    assert result["candidate"]["selected"] == ["owner"]
    assert len(result["no_peer"]["selected"]) == 5


def test_rank_shift_unit_invariant_missing_not_zero():
    x = np.array([0, 2, 5, 6, 7, 9, np.nan])
    y = np.array([3, 4, 10, np.nan])
    assert math.isclose(effect(x, y), effect(10 * x + 3, 10 * y + 3))
    assert effect(x, np.full(6, np.nan)) is None
    assert effect(np.ones(6), np.ones(4)) == 0.
    assert effect(np.ones(6), np.zeros(4), positive=True) == 0.


def parquet(rows):
    buffer = io.BytesIO()
    pq.write_table(pa.table(rows), buffer)
    return buffer.getvalue()


def test_custody_projection_no_names_no_unknown_success_and_prior_equivalence():
    normal = pa.array([datetime.fromtimestamp(t, tz=timezone.utc) for t in (0, 40, 50, 60, 80, 110, 180)],
                      type=pa.timestamp("us", tz="UTC"))
    incident = pa.array([datetime.fromtimestamp(t, tz=timezone.utc) for t in (230, 235, 245, 255, 270)],
                        type=pa.timestamp("us", tz="UTC"))
    token = "a" * 64
    blobs = {}
    for phase, clock in (("normal", normal), ("abnormal", incident)):
        n = len(clock)
        blobs[phase + "_traces.parquet"] = parquet({
            "time": clock, "duration": [12] * n, "service_name": ["sensitive-service"] * n,
            "span_name": ["sensitive-operation"] * n, "attr.status_code": ["Unset"] * n,
            "attr.http.response.status_code": [None] * (n - 1) + [503],
        })
    env = {"NORMAL_START": 0, "NORMAL_END": 216, "ABNORMAL_START": 225, "ABNORMAL_END": 300}
    panel, stack = project(token, env, blobs.get)
    service = token_for(token, "sensitive-service")
    assert panel.ids == (service,) and "sensitive" not in repr(panel.rows)
    assert stack.shape == (240, 6) and np.isnan(stack[:, 0]).all()  # logs absent, not zero
    assert np.nansum(stack[:, 3]) == 2 and stack[:, 5].sum() == 2
    assert np.isnan(stack[:10, 3]).all()
    out = score_panels(panel)
    assert all(set(out[phase]) >= {"candidate", "native_default", "native_v4", "iv_count", "iv_all_views"}
               for phase in ("normal", "incident"))
    assert set(out["incident"]["iv_count"]["ranking"]) == {service}
    with unittest.TestCase().assertRaisesRegex(ValueError, "non-clock"):
        project(token, dict(env, service="forbidden"), blobs.get)


def test_empty_roster_and_typed_status_abstain():
    assert typed_status(None, "Unset") is None
    assert typed_status(503, None) is True and typed_status(200, "Unset") is False
    assert typed_status("200.0", None) is None
    assert typed_status(True, None) is None
    assert typed_status(200, "Error") is True  # explicit failure overrides a plausible HTTP response
    assert typed_status(404, "Error") is True
    assert typed_status(404, "Unset", "SERVER") is None
    assert typed_status(404, "Unset", "CLIENT") is True
    assert typed_status(503, "OK") is None  # contradictory observation
    assert typed_status(100, None) is None
    out = score_panels(Panels({}, {}, (), {}))
    assert all(not v["selected"] and not v["ranking"] for row in out.values() for v in row.values())
