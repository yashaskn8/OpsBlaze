from __future__ import annotations

import pytest

from backend.evaluation.semantic_card_fusion import (
    CounterSemantics,
    fit_conditional,
    semantic_scores,
    verified_counter_rates,
)
from backend.evaluation.typed_operational_cards import EvidenceCard


def card(value, *, kind="metrics", descriptor="native", unit="opaque", count=100, spread=0.):
    return EvidenceCard(kind,"svc",descriptor,unit,count,0,59,"digest",value,value+spread,value)


def test_rate_requires_explicit_identity_monotonicity_temporality_and_unit():
    rows=[(0,0,1.),(1_000_000_000,0,3.),(2_000_000_000,2_000_000_000,10.),(3_000_000_000,2_000_000_000,14.)]
    assert verified_counter_rates(rows,CounterSemantics("bytes","stream",None,True))==()
    assert verified_counter_rates(rows,CounterSemantics("bytes",None,True,True))==()
    assert verified_counter_rates(rows,CounterSemantics("bytes","stream",True,True))==(
        (1_000_000_000,2.,"bytes/s"),(3_000_000_000,4.,"bytes/s"))
    with pytest.raises(ValueError,match="reversal"):
        verified_counter_rates([(1,0,3.),(2,0,1.)],CounterSemantics("bytes","stream",True,True))
    with pytest.raises(ValueError,match="timing"):
        verified_counter_rates([(0,0,1.),(0,0,2.)],CounterSemantics("bytes","stream",True,True))


def test_native_zero_baseline_without_reference_amplitude_is_unknown():
    score,c=semantic_scores([card(1e-12)],[[card(0.)],[card(0.)]])
    assert score=={} and c["unknown_native_scale"]==1


def test_noise_floor_unit_equivariance_and_no_unit_pooling():
    normals=[[card(10.,spread=2.)],[card(11.,spread=3.)]]
    a,_=semantic_scores([card(14.)],normals)
    b,_=semantic_scores([card(14e-9)],[[card(10e-9,spread=2e-9)],[card(11e-9,spread=3e-9)]])
    assert a["metrics"]==pytest.approx(b["metrics"])
    c,_=semantic_scores([card(14.,unit="different")],normals)
    assert c=={}


def test_binary_status_uses_observed_fraction_and_one_record_step_not_relative_zero_ratio():
    a=card(.01,kind="logs",unit="binary_level",count=100)
    zeros=card(0,kind="logs",unit="binary_level",count=100)
    score,c=semantic_scores([a],[[zeros],[zeros]])
    assert score["logs"]==pytest.approx(.5) and c["binary_rate_cards"]==1
    score,_=semantic_scores([zeros],[[a],[a]])
    assert score["logs"]==0


def test_conditional_model_is_shrunk_and_missing_score_abstains():
    oof=[(str(i),"a" if i<4 else "b",{"metrics":.1,"logs":.3},{"metrics":.7 if i<4 else .0,"logs":.5})
         for i in range(8)]
    m=fit_conditional(oof)
    assert 0<m.system_weights["a"][0]
    assert 0<m.system_weights["b"][0]
    assert m.predict("unknown",{})["conditional"] is None
    assert m.predict("a",{"metrics":.7})["conditional"]==pytest.approx(.7)


def test_exact_query_replays_do_not_multiply_score_and_conflicting_card_is_rejected():
    hot=card(100.,descriptor="hot")
    cold=card(1.,descriptor="cold")
    baseline=[[card(1.,descriptor="hot"),cold] for _ in range(2)]
    original=semantic_scores([hot,cold],baseline)
    assert semantic_scores([hot,cold]+[cold]*20,baseline)==original
    with pytest.raises(ValueError,match="ambiguous query"):
        semantic_scores([hot,cold,card(3.,descriptor="cold")],baseline)
