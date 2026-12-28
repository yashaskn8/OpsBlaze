"""Real local DB controls for operational admission, bounded concurrency and replay."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.models import Evidence, Incident, ProbeCall
from backend.probes import operational_gateway as gateway
from backend.probes.gateway import ProbeDenied
from backend.probes.operational_targets import clear_operational_target_cache, get_operational_target
from test_operational_config_snapshot import _incident, _registry


@pytest.fixture
def config(tmp_path, monkeypatch):
    tenant = "scope-" + uuid4().hex[:8]
    _registry(tmp_path, monkeypatch, tenant)
    try:
        yield tenant, get_operational_target(tenant,"target")
    finally:
        clear_operational_target_cache()


async def test_new_step_admission_never_uses_budget_or_evidence_for_bad_scope(sessions_fixture,config):
    tenant,cfg=config
    ident=await _incident(sessions_fixture,tenant)
    args=[(tenant,ident,0,"step must be positive"),
          ("foreign",ident,1,"tenant mismatch"),
          (tenant,uuid4(),1,"incident not found"),
          (tenant,ident,2,"next sequential step")]
    for t,i,step,msg in args:
        with pytest.raises(ProbeDenied,match=msg):
            await gateway.invoke_operational_probe(sessions_fixture,t,i,step,"ops.dependencies",cfg)
    async with sessions_fixture() as s:
        assert (await s.get(Incident,ident)).probe_used == 0
        assert await s.scalar(select(func.count()).select_from(ProbeCall)) == 0
    async with sessions_fixture() as s,s.begin():
        inc=await s.get(Incident,ident)
        inc.status_projection="CANCELLED"
    with pytest.raises(ProbeDenied,match="no longer investigable"):
        await gateway.invoke_operational_probe(sessions_fixture,tenant,ident,1,"ops.dependencies",cfg)
    async with sessions_fixture() as s:
        assert await s.scalar(select(func.count()).select_from(Evidence))==0


@pytest.mark.parametrize("corruption,reason",[
    ("digest","digest mismatch"),
    ("expired","evidence expired"),
    ("missing","result is inconsistent"),
    ("different_catalog","identity changed"),
])
async def test_replay_never_replaces_corrupt_or_unusable_receipts(sessions_fixture,config,corruption,reason):
    tenant,cfg=config; ident=await _incident(sessions_fixture,tenant)
    first=await gateway.invoke_operational_probe(sessions_fixture,tenant,ident,1,"ops.dependencies",cfg)
    assert first.outcome=="OK"
    replay_catalog="ops.dependencies"
    async with sessions_fixture() as s,s.begin():
        ev=await s.get(Evidence,first.evidence_id)
        call=await s.scalar(select(ProbeCall).where(ProbeCall.incident_id==ident))
        if corruption=="digest":
            ev.sha256="0"*64
        elif corruption=="expired":
            ev.expires_at=datetime.now(UTC)-timedelta(days=1)
        elif corruption=="missing":
            call.evidence_id=None
        else:
            replay_catalog="ops.health"
    with pytest.raises(ProbeDenied,match=reason):
        await gateway.invoke_operational_probe(sessions_fixture,tenant,ident,1,replay_catalog,cfg)
    async with sessions_fixture() as s:
        assert await s.scalar(select(func.count()).select_from(Evidence))==1
        assert await s.scalar(select(func.count()).select_from(ProbeCall))==1
        assert (await s.get(Incident,ident)).probe_used==1


async def test_reservation_saturation_is_bounded_and_denied_without_any_collection(sessions_fixture,config,monkeypatch):
    tenant,cfg=config
    ident=await _incident(sessions_fixture,tenant)
    stam=datetime.now(UTC)
    other_ids=[await _incident(sessions_fixture,tenant) for _ in range(4)]
    async with sessions_fixture() as s,s.begin():
        for other in other_ids:
            inc=await s.get(Incident,other);inc.probe_used=1
            s.add(ProbeCall(id=uuid4(),incident_id=other,step_no=1,catalog_id="ops.dependencies",
                            outcome="RESERVED",created_at=stam))
    seen=[]
    async def never(*args):
        seen.append(args)
        raise AssertionError("reservation must be denied")
    monkeypatch.setattr(gateway,"_collect_operational_payload",never)
    with pytest.raises(ProbeDenied,match="concurrency limit"):
        await gateway.invoke_operational_probe(sessions_fixture,tenant,ident,1,"ops.dependencies",cfg)
    assert seen==[]
    async with sessions_fixture() as s:
        assert (await s.get(Incident,ident)).probe_used==0
        assert await s.scalar(select(func.count()).select_from(ProbeCall))==4
        assert await s.scalar(select(func.count()).select_from(Evidence))==0


@pytest.mark.parametrize("mode",["missing","identity"])
async def test_publish_does_not_recreate_lost_or_rebound_reservation(sessions_fixture,config,mode):
    tenant,cfg=config; ident=await _incident(sessions_fixture,tenant)
    stamp=datetime.now(UTC)
    res=await gateway._reserve(sessions_fixture,tenant,ident,1,"ops.dependencies",cfg,stamp)
    async with sessions_fixture() as s,s.begin():
        call=await s.get(ProbeCall,res.call_id)
        if mode=="missing":
            await s.delete(call)
        else:
            call.catalog_id="ops.health"
    args=(sessions_fixture,tenant,ident,res,"ops.dependencies",cfg,
          {"kind":"service_dependencies","prov":"registry","edges":[]},"VALID",stamp,stamp)
    if mode=="missing":
        result=await gateway._publish(*args)
        assert result.outcome=="UNAVAILABLE" and result.evidence_id is None
    else:
        with pytest.raises(ProbeDenied,match="identity mismatch"):
            await gateway._publish(*args)
    async with sessions_fixture() as s:
        assert await s.scalar(select(func.count()).select_from(Evidence))==0


def test_runtime_location_omission_and_oversize_evidence_preserve_limits():
    stamp=datetime.now(UTC)
    kwargs=dict(catalog_id="ops.runtime",target_id="target",revision="a"*12,
                observed=stamp,collected=stamp,max_bytes=512)
    payload={"kind":"runtime_diagnostics","service":"api","process_running":True,"source_location":{"path":"a"*512}}
    excerpt,ok=gateway._build_excerpt(payload,**kwargs)
    assert ok and "source_location" not in excerpt and '"process_running":true' in excerpt
    excerpt,ok=gateway._build_excerpt({"kind":"runtime_diagnostics","oversized":"x"*700},**kwargs)
    assert not ok and '"TRUNCATED"' in excerpt and len(excerpt.encode())<=512
    with pytest.raises(ProbeDenied,match="bounded evidence"):
        gateway._build_excerpt(payload,**(kwargs|{"max_bytes":1}))
