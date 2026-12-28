"""Malformed or extraneous input cannot alter valid causal evidence."""
from collections import defaultdict
from dataclasses import replace

import pytest

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case

FLAT = [10.0] * 30
SHIFT = [100.0] * 30


def test_precomputed_metric_roster_is_exact_and_unknown_count_is_not_a_crash():
    cfg = replace(CausalEngineConfig(), enable_adaptive_fusion=False)
    args = {"candidates": ["measured", "unobserved"], "series_by_column": {}, "config": cfg,
            "log_v2": {"unobserved": {"pre_total": 3, "post_total": 3}}}
    expected = rank_causal_case(**args, precomputed_metrics=({"measured": (6.0, 1, "cpu")}, defaultdict(int, {"measured": 1})))
    actual = rank_causal_case(**args, precomputed_metrics=({"measured": (6.0, 1, "cpu"), "ghost": (100., 0, "cpu")}, {"measured": 1, "ghost": 7}))
    assert actual == expected


def test_out_of_roster_precomputed_metrics_cannot_inflate_numeric_coverage():
    args = {"candidates": ["measured"], "series_by_column": {}}
    expected = rank_causal_case(**args, precomputed_metrics=({"measured": (6.0, 1, "cpu")}, {"measured": 1}))
    actual = rank_causal_case(**args, precomputed_metrics=({"measured": (6.0, 1, "cpu"), "ghost": (100., 0, "cpu")}, {"measured": 1, "ghost": 7}))
    assert actual == expected
    assert actual["evidence_quality"] == 1.0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 1e308, True, "10"])
@pytest.mark.parametrize("factory", [CausalEngineConfig, CausalEngineConfig.omega_xi_v4])
def test_bad_metric_column_does_not_erase_independent_valid_channel(bad, factory):
    cfg = factory()
    args = {"candidates": ["valid", "invalid"], "config": cfg}
    expected = rank_causal_case(**args, series_by_column={"valid_cpu": (FLAT, SHIFT)})
    actual = rank_causal_case(**args, series_by_column={"valid_cpu": (FLAT, SHIFT), "invalid_cpu": ([bad] * 30, SHIFT)})
    assert actual == expected
    assert not actual["abstain"] and actual["ranking"][0] == "valid"


def test_v6_strict_contract_still_rejects_invalid_source_instead_of_silently_sanitizing():
    cfg = CausalEngineConfig.omega_xiii_v6()
    with pytest.raises(ValueError, match="finite bounded numbers"):
        rank_causal_case(candidates=["valid", "invalid"], series_by_column={"valid_cpu": (FLAT, SHIFT), "invalid_cpu": ([float("nan")] * 30, SHIFT)}, config=cfg)


@pytest.mark.parametrize("bad", [(float("nan"), 1, "cpu"), (4.0, True, "cpu"), (4.0, 1, None)])
def test_malformed_cached_values_are_unobserved_not_forged_metric_evidence(bad):
    args = {"candidates": ["valid", "invalid"], "series_by_column": {}}
    expected = rank_causal_case(**args, precomputed_metrics=({"valid": (6.0, 0, "cpu")}, {"valid": 1}))
    actual = rank_causal_case(**args, precomputed_metrics=({"valid": (6.0, 0, "cpu"), "invalid": bad}, {"valid": 1, "invalid": 100}))
    assert actual == expected


def test_existing_strict_tuple_window_contract_matches_list_inputs():
    cfg = CausalEngineConfig.omega_xiii_v6()
    args = {"candidates": ["valid"], "config": cfg}
    expected = rank_causal_case(**args, series_by_column={"valid_cpu": (FLAT, SHIFT)})
    actual = rank_causal_case(**args, series_by_column={"valid_cpu": (tuple(FLAT), tuple(SHIFT))})
    assert actual == expected
