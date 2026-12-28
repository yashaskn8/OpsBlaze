"""A column equal to an observed service is not a shorter peer's KPI."""

from dataclasses import replace
from math import exp

import pytest

from backend.evaluation.causal_rca_engine import CausalEngineConfig,rank_causal_case
from backend.evaluation.multimodal_rca import rank_multimodal_case
from backend.evaluation.rca_research_baselines import baro_repro


def native(case):
    return rank_causal_case(**case)


def v4(case):
    return rank_causal_case(**case,config=CausalEngineConfig.omega_xi_v4())


def multimodal(case):
    return rank_multimodal_case(**case)


def simple(case):
    return {"ranking":baro_repro(case["candidates"],case["series_by_column"])}


@pytest.mark.parametrize("rank",[native,v4,multimodal,simple])
def test_exact_service_identity_takes_precedence_over_shorter_prefix(rank):
    candidates=["orders","orders_api"]
    pre=[10.0]*60
    post=[10.0]*5+[50.0]*55
    case={"candidates":candidates,"series_by_column":{"orders_api":(pre,post)}}
    result=rank(case)
    assert result["ranking"][0]=="orders_api"
    # A genuine delimiter-qualified KPI also retains its owner.
    renamed={"candidates":candidates,"series_by_column":{"orders_api_latency":(pre,post)}}
    result2=rank(renamed)
    assert result2["ranking"]==result["ranking"]


@pytest.mark.parametrize("rank",[native,v4,multimodal,simple])
def test_short_service_with_actual_metric_suffix_remains_short(rank):
    case={"candidates":["orders","orders_api"],
          "series_by_column":{"orders_cpu":([10.0]*60,[80.0]*60)}}
    assert rank(case)["ranking"][0]=="orders"


@pytest.mark.parametrize("rank",[native,v4,multimodal])
def test_empty_candidate_population_returns_explicit_abstention(rank):
    out=rank({"candidates":[],"series_by_column":{}})
    assert out["abstain"] and out["ranking"]==[] and out["hypotheses"]==[]
    assert out["abstain_reason"]=="no_candidate_services"


def test_calibrated_probability_does_not_override_metric_admission_or_rank():
    case={"candidates":["orders"],"series_by_column":{"orders_cpu":([10.0]*30,[50.0]*30)}}
    plain=rank_causal_case(**case)
    negative=rank_causal_case(**case,config=replace(CausalEngineConfig(),cal_slope=0.0,cal_intercept=-2.0))
    positive=rank_causal_case(**case,config=replace(CausalEngineConfig(),cal_slope=0.0,cal_intercept=2.0))
    assert negative["confidence"]==round(1/(1+exp(2)),4)
    assert positive["confidence"]==round(1/(1+exp(-2)),4)
    assert negative["ranking"]==positive["ranking"]==plain["ranking"]
    assert negative["abstain"]==positive["abstain"]==plain["abstain"]
