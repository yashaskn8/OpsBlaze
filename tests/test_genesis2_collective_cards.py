from __future__ import annotations

from dataclasses import replace

import pytest

from backend.evaluation.dependence_fusion import fit_oof
from backend.evaluation.typed_operational_cards import (
    MeasuredSample,
    as_families,
    card_distances,
    extract_cards,
)


def sample(ref="a",val=42.0):
    return MeasuredSample("metrics","svc","queue_depth","publisher_items",100,ref,val)


def test_measurement_admission_and_provenance_not_a_failure_claim():
    rows=[sample(),sample(),sample("b",3.),sample("c",.5)]
    cards,count=extract_cards(rows,window_ns=500)
    assert count == {"received":4,"duplicate":1,"conflict":0,"invalid":0,"admitted":3}
    card=cards[0]
    assert card.count==3 and card.median==3.
    assert not hasattr(card,"outcome") and not hasattr(card,"effect_authorized")
    assert cards==extract_cards(reversed(rows),window_ns=500)[0]
    assert card.lineage_sha256!=extract_cards([rows[0],rows[2],sample("c",.6)],window_ns=500)[0][0].lineage_sha256


def test_conflicting_identity_and_nonfinite_or_future_do_not_train():
    x=sample()
    rows=[x,replace(x,value=1.),replace(x,service="other"),
          replace(x,record_ref="b",time_ns=500),replace(x,record_ref="c",value=float("nan"))]
    cards,stats=extract_cards(rows,window_ns=500)
    assert cards==()
    assert stats["conflict"]==3 and stats["invalid"]==2 and stats["admitted"]==0


def test_reference_scope_and_unit_do_not_silently_mix():
    x=sample(val=7.)
    query=extract_cards([x],window_ns=500)[0]
    prior=extract_cards([sample(val=2.)],window_ns=500)[0]
    wrong=extract_cards([replace(x,unit="other")],window_ns=500)[0]
    assert card_distances(query,[prior,wrong])[0]=={}
    scores,support=card_distances(query,[prior,prior])
    assert scores["metrics"]==pytest.approx(5/9)
    assert support[0].observed_card_sha256==query[0].lineage_sha256
    assert len(support[0].normal_card_sha256s)==2


def test_rare_error_indicator_preserves_real_fraction():
    rows=[MeasuredSample("logs","svc","error_level_share","binary_level",i,str(i),float(i==0)) for i in range(100)]
    cards,_=extract_cards(rows,window_ns=500)
    assert cards[0].median==cards[0].q95==0.0
    assert cards[0].mean==.01
    assert list(as_families(cards)["logs"].values())==[.01,.01]


def test_grouped_oof_fit_and_missing_support_abstain():
    pairs=[(str(i),{"metrics":.1+.01*i,"logs":.3},{"metrics":.6,"logs":.3}) for i in range(6)]
    model=fit_oof(pairs)
    assert model.predict({})["regularized"] is None
    assert model.predict({"metrics":.8})["dependence"]==pytest.approx(.8)
    assert model.predict({"metrics":.8})["regularized"]>model.predict({"metrics":.2})["regularized"]
    with pytest.raises(ValueError,match="repeated"):
        fit_oof([*pairs,pairs[0]])


def test_primary_reference_cannot_claim_different_subject_across_descriptors():
    x=sample()
    rows=[x,replace(x,descriptor="another",service="other"),replace(x,descriptor="third")]
    cards,stats=extract_cards(rows,window_ns=500)
    assert cards==()
    assert stats["conflict"]==3 and stats["admitted"]==0


def test_single_record_can_support_multiple_fields_without_new_producers():
    x=sample()
    rows=[x,replace(x,descriptor="another",unit="publisher_other")]
    cards,stats=extract_cards(rows,window_ns=500)
    assert len(cards)==2 and stats["admitted"]==2
    assert len(as_families(cards))==1
