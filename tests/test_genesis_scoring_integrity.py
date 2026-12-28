"""Custodial invariants only. These controls are not new field observations."""

import hashlib
import json

import pytest

from scripts.score_genesis_forecast import grade as grade_forecast
from scripts.score_genesis_rca import _matching
from scripts.score_genesis_rca import grade as grade_rca


def test_one_alternative_cannot_satisfy_two_required_sources():
    allowed = {"a": {"a", "alt"}, "b": {"b", "alt"}}
    assert _matching({"alt"}, allowed) == 1
    assert _matching({"a", "alt"}, allowed) == 2


def test_top1_is_not_complete_root_set(tmp_path):
    case = {
        "case_id": "a",
        "candidate_roster": ["x", "y"],
        "methods": {
            "baseline": {
                "ranking": ["x", "y"],
                "roots": ["x"],
                "cpu_s": 0.0,
                "abstain": False,
            }
        },
    }
    key = [
        {
            "case_id": "a",
            "group": "held",
            "faults": [
                {"service": s, "role": "required", "also_accept": []}
                for s in ["x", "y"]
            ],
            "edges": [],
            "process_applicable": False,
        }
    ]
    pp, kp = tmp_path / "p", tmp_path / "k"
    pp.write_text(json.dumps(case))
    kp.write_text(json.dumps(key))
    metrics = grade_rca(pp, kp, hashlib.sha256(pp.read_bytes()).hexdigest())["methods"][
        "baseline"
    ]["all"]
    assert (
        metrics["top1_count"],
        metrics["all_required_recalled_count"],
        metrics["exact_complete_set_count"],
    ) == (1, 0, 0)
    with pytest.raises(ValueError, match="prediction lock"):
        grade_rca(pp, kp, "wrong lock")


def test_empty_rca_roster_fails_explicitly(tmp_path):
    pp, kp = tmp_path / "p", tmp_path / "k"
    pp.write_bytes(b"")
    kp.write_text("[]")
    with pytest.raises(ValueError, match="empty"):
        grade_rca(pp, kp, hashlib.sha256(b"").hexdigest())


def test_dropped_incumbent_must_not_yield_candidate_only_success():
    obs = {"series": [1.0, 2.0] * 12, "calibration_end": 12, "dev_end": 6, "stride": 6}
    rows = [
        {
            "origin": o,
            "horizon": h,
            "method": "online_raw",
            "estimate": 1.5,
            "lower": 1.0,
            "upper": 2.0,
        }
        for o in [12, 18]
        for h in [1, 3, 6]
    ]
    with pytest.raises(ValueError, match="required comparator"):
        grade_forecast(
            obs, {"protocol": {"score_start": 12}, "rows": rows, "costs": {}}
        )
