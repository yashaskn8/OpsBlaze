"""Owned local fixtures: no endpoint contact, effects or protected labels."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest

import backend.live_collector as c
from tests.test_live_collector_defensive_contracts import BASE, NOW, mock_http


def _run_response():
    return {"dag_runs":[{"dag_id":"d","dag_run_id":"r","state":"success"}]}


def _task(name, index=-1, tries=2, state="success"):
    return dict(task_id=name,map_index=index,try_number=tries,state=state,dag_id="d",dag_run_id="r")


def _airflow(mock, monkeypatch):
    return mock_http(monkeypatch,{
        "/health":(200,{"metadatabase":{"status":"healthy"},"scheduler":{"status":"healthy"}}),
        "/api/v1/pools":(200,{"pools":[],"total_entries":0}),
        "/api/v1/dags/~/dagRuns":(200,_run_response()),
        "/api/v1/dags/d/dagRuns/r/taskInstances":mock,
    })


async def _poll(state,now=NOW):
    return await c.collect_airflow_api_observations(
        BASE,tenant="t",source="af",state=state,max_retries=0,now=now)


def _retry_events(events):
    return [e for e in events if e.event_id.startswith("af-retry-")]


def test_partial_log_roster_and_backlog_not_fresh_then_recovers_after_restart(tmp_path):
    a,b=tmp_path/"a.log",tmp_path/"b.log"
    a.write_bytes(b"ERROR one\nERROR two\n")
    state=c.CollectorState(last_success_by_source={"logs":(NOW-timedelta(seconds=1)).isoformat()})
    ev,cnt=c.collect_log_file_observations({"a":a,"b":b},tenant="t",source="logs",
                                       state=state,now=NOW,max_lines_per_file=1)
    assert len(ev)==1 and cnt["files_pending"]==1 and cnt["files_unavailable"]==1
    assert state.log_offsets[str(a.resolve())]==len(b"ERROR one\n")
    assert not c.collector_freshness_report(state,["logs"],now=NOW)["all_fresh"]
    assert state.last_success_by_source["logs"]==(NOW-timedelta(seconds=1)).isoformat()
    checkpoint=tmp_path/"state.json"
    state.save(checkpoint)
    state=c.CollectorState.load(checkpoint)
    assert "logs" in state.log_incomplete_sources and state.consecutive_failures["logs"]==1
    b.write_bytes(b"INFO quiet\n")
    second,cnt=c.collect_log_file_observations({"a":a,"b":b},tenant="t",source="logs",
                                            state=state,now=NOW+timedelta(seconds=1))
    assert len(second)==1 and second[0].event_id!=ev[0].event_id
    assert cnt["files_complete"]==2 and not cnt["files_pending"] and not cnt["files_unavailable"]
    assert c.collector_freshness_report(state,["logs"],now=NOW+timedelta(seconds=1))["all_fresh"]
    assert state.consecutive_failures["logs"]==0 and "logs" not in state.log_incomplete_sources
    old_offset=state.log_offsets.copy()
    with pytest.raises(ValueError,match="regresses"):
        c.collect_log_file_observations({"a":a,"b":b},tenant="t",source="logs",state=state,now=NOW)
    assert state.log_offsets==old_offset


def test_log_pending_partial_and_rotated_are_not_success(tmp_path):
    p=tmp_path/"log"
    p.write_bytes(b"ERROR previous\n")
    state=c.CollectorState()
    settings=dict(tenant="t",source="log",state=state,now=NOW)
    _,cnt=c.collect_log_file_observations({"x":p},**settings)
    assert cnt["files_complete"]==1
    with p.open("ab") as f:
        f.write(b"ERROR partly written")
    events,cnt=c.collect_log_file_observations({"x":p},**settings)
    assert not events and cnt["files_pending"]==1
    assert not c.collector_freshness_report(state,["log"],now=NOW)["all_fresh"]
    with p.open("ab") as f:
        f.write(b"\n")
    events,cnt=c.collect_log_file_observations({"x":p},**settings)
    assert len(events)==1 and cnt["files_complete"]==1
    new=tmp_path/"new"
    new.write_bytes(b"ERROR rotated\n")
    new.replace(p)
    events,cnt=c.collect_log_file_observations({"x":p},**settings)
    assert len(events)==1 and cnt["files_rotated"]==1 and cnt["files_pending"]==1
    assert not c.collector_freshness_report(state,["log"],now=NOW)["all_fresh"]
    assert c.collect_log_file_observations({"x":p},**settings)[1]["files_complete"]==1


@pytest.mark.asyncio
async def test_paginated_tasks_and_mapped_retry_ids_retained_without_false_inspected(monkeypatch):
    offsets=[]
    def task_page(req):
        off=int(req.url.params["offset"]); offsets.append(off)
        vals=[_task("map",0),_task("map",1)] if off==0 else [_task("late",tries=3)]
        return httpx.Response(200,json={"task_instances":vals,"total_entries":3})
    _airflow(task_page,monkeypatch)
    state=c.CollectorState()
    state.remember(c._stable_id("af-tasks-inspected","d","r","success"))  # old partial marker
    events,snap=await _poll(state)
    retries=_retry_events(events)
    assert sorted(x.queue_depth for x in retries)==[2,2,3]
    assert len({x.event_id for x in retries})==3 and offsets==[0,2]
    assert snap["task_rows_observed"]==3 and snap["task_pages_read"]==2
    assert snap["task_probe_status"]=="INCOMPLETE" and snap["task_rosters_retryable"]==1
    assert not c.collector_freshness_report(state,["af"],now=NOW)["all_fresh"]
    second,snap2=await _poll(state)
    assert offsets==[0,2,0,2] and not _retry_events(second)
    assert snap2["task_rosters_inspected"]==0


@pytest.mark.asyncio
async def test_unknown_retry_state_never_consumes_terminal_identity_or_marks_complete(monkeypatch):
    status="up_for_retry"; calls=0
    def page(_req):
        nonlocal calls
        calls+=1
        return httpx.Response(200,json={"task_instances":[_task("t",state=status)],"total_entries":1})
    _airflow(page,monkeypatch)
    state=c.CollectorState()
    first,snap1=await _poll(state)
    assert [e.outcome for e in _retry_events(first)]==["failure"]
    assert snap1["task_rosters_retryable"]==1
    status="success"
    second,snap2=await _poll(state,NOW+timedelta(seconds=1))
    assert [e.outcome for e in _retry_events(second)]==["success"]
    assert snap2["task_probe_status"]=="SELECTED_RUNS_OBSERVED" and snap2["task_rosters_inspected"]==1
    assert c.collector_freshness_report(state,["af"],now=NOW+timedelta(seconds=1))["all_fresh"]
    third,_=await _poll(state,NOW+timedelta(seconds=2))
    assert calls==2 and not _retry_events(third)


@pytest.mark.asyncio
async def test_task_page_malformed_or_repeated_roster_never_inspected_and_bounded(monkeypatch):
    offsets=[]
    def page(req):
        offsets.append(int(req.url.params["offset"]))
        return httpx.Response(200,json={"task_instances":[_task("same"),_task("wrong",state=["bad"]),
                                                         _task("other")], "total_entries":4000})
    _airflow(page,monkeypatch)
    state=c.CollectorState()
    ev,snap=await _poll(state)
    assert offsets==[0,3,6,9]
    assert snap["task_rows_observed"]==3 and len(_retry_events(ev))==2
    assert snap["task_rosters_retryable"]==1 and snap["task_rosters_inspected"]==0
    assert not c.collector_freshness_report(state,["af"],now=NOW)["all_fresh"]
    second,_=await _poll(state)
    assert len(offsets)==8 and not _retry_events(second)


@pytest.mark.asyncio
async def test_cancellation_does_not_advance_unreturned_event_ids_or_freshness(monkeypatch):
    actual=httpx.AsyncClient
    cancelled=True
    async def handler(req):
        if req.url.path=="/health":
            return httpx.Response(200,json={"metadatabase":{"status":"healthy"},"scheduler":{"status":"healthy"}})
        if req.url.path=="/api/v1/pools":
            if cancelled:
                raise asyncio.CancelledError
            return httpx.Response(200,json={"pools":[],"total_entries":0})
        if req.url.path.endswith("dagRuns"):
            return httpx.Response(200,json=_run_response())
        return httpx.Response(200,json={"task_instances":[_task("retry")],"total_entries":1})
    def factory(**kwargs):
        kwargs.pop("transport",None)
        return actual(transport=httpx.MockTransport(handler),**kwargs)
    monkeypatch.setattr(c.httpx,"AsyncClient",factory)
    state=c.CollectorState()
    with pytest.raises(asyncio.CancelledError):
        await _poll(state)
    assert not state.seen_event_ids and not state.last_success_by_source and not state.airflow_last_poll
    assert not state.airflow_poll_revision and state.airflow_owner is None
    cancelled=False
    ev,snap=await _poll(state)
    assert len(_retry_events(ev))==1 and sum(x.event_id.startswith("af-run-") for x in ev)==1
    assert any(x.asset=="airflow-scheduler" for x in ev) and snap["task_rosters_inspected"]==1
    assert state.airflow_poll_revision["af"]==1
    old=state.seen_event_ids.copy()
    with pytest.raises(ValueError,match="regresses"):
        await _poll(state,NOW-timedelta(seconds=1))
    assert state.seen_event_ids==old


@pytest.mark.asyncio
async def test_same_timestamp_overlapping_staged_poll_cannot_overwrite_newer_commit(monkeypatch):
    actual=httpx.AsyncClient
    enter,release=asyncio.Event(),asyncio.Event()
    n=0
    async def handler(req):
        nonlocal n
        if req.url.path=="/health":
            n+=1
            if n==1:
                enter.set()
                await release.wait()
            return httpx.Response(200,json={"metadatabase":{"status":"healthy"},"scheduler":{"status":"healthy"}})
        if req.url.path=="/api/v1/pools":
            return httpx.Response(200,json={"pools":[],"total_entries":0})
        if req.url.path.endswith("dagRuns"):
            return httpx.Response(200,json={"dag_runs":[]})
        return httpx.Response(404)
    def factory(**kwargs):
        kwargs.pop("transport",None)
        return actual(transport=httpx.MockTransport(handler),**kwargs)
    monkeypatch.setattr(c.httpx,"AsyncClient",factory)
    state=c.CollectorState()
    first=asyncio.create_task(_poll(state))
    await enter.wait()
    second,_=await _poll(state)
    assert second and state.airflow_poll_revision["af"]==1
    ids=state.seen_event_ids.copy()
    release.set()
    with pytest.raises(ValueError,match="overlapping"):
        await first
    assert state.airflow_poll_revision["af"]==1 and state.seen_event_ids==ids


@pytest.mark.asyncio
async def test_task_body_budget_preserves_valid_run_outcome_but_not_completeness(monkeypatch):
    _airflow(lambda _req:httpx.Response(200,content=b"x"*(2*1024*1024+1)),monkeypatch)
    state=c.CollectorState()
    ev,snap=await _poll(state)
    assert any(x.asset=="airflow-worker" and x.queue_depth is None for x in ev)
    assert not _retry_events(ev) and snap["task_pages_read"]==0
    assert snap["task_probe_status"]=="INCOMPLETE"


def test_fair_global_log_emission_budget_preserves_offsets_and_no_starvation(monkeypatch,tmp_path):
    monkeypatch.setattr(c,"_LOG_POLL_MAX_EVENTS",6)
    paths={f"a{i}":tmp_path/f"a{i}.log" for i in range(3)}
    for path in paths.values():
        path.write_bytes(b"ERROR entry\n"*3)
    st=c.CollectorState()
    kw=dict(tenant="t",source="logs",state=st,now=NOW,max_lines_per_file=10)
    first,cnt=c.collect_log_file_observations(paths,**kw)
    assert len(first)==6 and cnt["emission_budget_per_file"]==2 and cnt["files_pending"]==3
    assert {ev.asset for ev in first}==set(paths)
    second,cnt=c.collect_log_file_observations(paths,**kw)
    assert len(second)==3 and len({e.event_id for e in first+second})==9
    assert cnt["files_complete"]==3 and c.collector_freshness_report(st,["logs"],now=NOW)["all_fresh"]


@pytest.mark.asyncio
async def test_distinct_airflow_sources_have_separate_dedup_cache_and_tenant_binding(monkeypatch,tmp_path):
    requests=_airflow((200,{"task_instances":[_task("same")],"total_entries":1}),monkeypatch)
    state=c.CollectorState()
    async def poll(src,tenant="t"):
        return await c.collect_airflow_api_observations(
            BASE,tenant=tenant,source=src,state=state,now=NOW,max_retries=0)
    one,_=await poll("a")
    two,_=await poll("b")
    assert len(_retry_events(one))==len(_retry_events(two))==1
    assert _retry_events(one)[0].event_id==_retry_events(two)[0].event_id
    assert _retry_events(one)[0].source=="a" and _retry_events(two)[0].source=="b"
    assert all(any(e.event_id.startswith("af-run-") for e in xs) for xs in (one,two))
    saved=tmp_path/"scoped.json"
    state.save(saved)
    state=c.CollectorState.load(saved)
    assert not _retry_events((await poll("a"))[0]) and not _retry_events((await poll("b"))[0])
    before=len(requests)
    with pytest.raises(ValueError,match="another tenant"):
        await poll("a","other-tenant")
    assert len(requests)==before


@pytest.mark.asyncio
async def test_legacy_unscoped_event_cache_requires_explicit_migration_not_replay(monkeypatch):
    requests=_airflow((200,{"task_instances":[_task("r")],"total_entries":1}),monkeypatch)
    state=c.CollectorState()
    old=c._stable_id("af-run","d","r","success")
    state.remember(old)
    state.remember(c._stable_id("af-tasks-inspected","d","r","success"))
    with pytest.raises(ValueError,match="explicit provider binding"):
        await _poll(state)
    assert not requests and state.seen_event_ids[0]==old
    state.bind_legacy_airflow_cache(tenant="t",source="af")
    ev,_=await _poll(state)
    assert old not in {e.event_id for e in ev}  # signed old identity retained
    assert len(_retry_events(ev))==1  # legacy inspection marker must be reopened
    second,_=await c.collect_airflow_api_observations(
        BASE,tenant="t",source="different",state=state,now=NOW,max_retries=0)
    assert old in {e.event_id for e in second}
    state.remember(c._stable_id("af-run","different","r","success"))
    with pytest.raises(ValueError,match="explicit reconciliation"):
        state.bind_legacy_airflow_cache(tenant="t",source="af")


@pytest.mark.asyncio
async def test_scoped_airflow_checkpoint_without_tenant_binding_fails_closed(monkeypatch):
    requests=_airflow((200,{"task_instances":[],"total_entries":0}),monkeypatch)
    state=c.CollectorState(seen_event_ids=["afscope:damaged-checkpoint:af-run-lost-owner"])
    with pytest.raises(ValueError,match="lacks its tenant binding"):
        await _poll(state)
    with pytest.raises(ValueError,match="lacks its tenant binding"):
        state.bind_legacy_airflow_cache(tenant="t",source="af")
    assert not requests
