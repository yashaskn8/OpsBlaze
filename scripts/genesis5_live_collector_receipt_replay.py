"""Owned deterministic baseline/repair comparison for live collector reliability."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import file_digest
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import tracemalloc
from unittest.mock import patch

import httpx

import backend.live_collector as candidate

BASELINE="9ff4ce44772fbe595a256c0bdb092697703a6acc"
BASELINE_SHA="527c75402c32f288f3c2c28a386da647b0850cab61d9389feaade73373c86fbd"
NOW=datetime(2026,4,1,tzinfo=UTC)
ROUNDS=100


def sha(path):
    with path.open("rb") as f:
        return file_digest(f,"sha256").hexdigest()


def load_baseline(path):
    if sha(path)!=BASELINE_SHA:
        raise ValueError("baseline source digest mismatch")
    spec=importlib.util.spec_from_file_location("w4_owned_verified_incumbent",path)
    module=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=module
    spec.loader.exec_module(module)
    return module


def logs(module,directory):
    a,b=directory/"present.log",directory/"missing.log"
    a.write_bytes(b"ERROR first\nERROR second\n")
    s=module.CollectorState()
    one,counts=module.collect_log_file_observations(
        {"a":a,"b":b},tenant="controlled",source="logs",state=s,now=NOW,max_lines_per_file=1)
    first={"facts":len(one),"bytes_total":a.stat().st_size,"bytes_processed":s.log_offsets[str(a.resolve())],
           "fresh":module.collector_freshness_report(s,["logs"],now=NOW)["all_fresh"],
           "counts":counts}
    b.write_bytes(b"INFO available\n")
    two,counts=module.collect_log_file_observations(
        {"a":a,"b":b},tenant="controlled",source="logs",state=s,now=NOW+timedelta(seconds=1))
    second={"facts":len(two),"unique_facts":len({e.event_id for e in one+two}),
            "fresh":module.collector_freshness_report(s,["logs"],now=NOW+timedelta(seconds=1))["all_fresh"],
            "counts":counts}
    try:
        module.collect_log_file_observations({"a":a,"b":b},tenant="controlled",source="logs",state=s,now=NOW)
        reordered_rejected=False
    except ValueError:
        reordered_rejected=True
    return dict(partial_poll=first,complete_poll=second,reordered_rejected=reordered_rejected)


def _task(name,index,tries):
    return dict(task_id=name,map_index=index,try_number=tries,state="success",dag_id="d",dag_run_id="r")


def _factory(handler):
    def factory(**kw):
        kw.pop("transport",None)
        return httpx.AsyncClient(transport=httpx.MockTransport(handler),**kw)
    return factory


async def task_trials(module,rounds):
    calls=[]; offsets=[]; emitted=[]; repeated=[]; complete=[]
    def handler(req):
        if req.method!="GET" or req.url.host!="owned-fixture.invalid":
            raise ValueError("untrusted fixture route")
        path=req.url.path;calls.append(path)
        if path=="/health":
            return httpx.Response(200,json={"metadatabase":{"status":"healthy"},"scheduler":{"status":"healthy"}})
        if path=="/api/v1/pools":
            return httpx.Response(200,json={"pools":[],"total_entries":0})
        if path.endswith("dagRuns"):
            return httpx.Response(200,json={"dag_runs":[{"dag_id":"d","dag_run_id":"r","state":"success"}]})
        if path.endswith("taskInstances"):
            off=int(req.url.params.get("offset",0));offsets.append(off)
            items=[_task("mapped",0,2),_task("mapped",1,2)] if off==0 else [_task("later",-1,3)]
            return httpx.Response(200,json={"task_instances":items,"total_entries":3})
        return httpx.Response(404)
    with patch.object(module,"_collector_http_client",_factory(handler)):
        for _ in range(rounds):
            state=module.CollectorState()
            kw=dict(tenant="controlled",source="af",state=state,now=NOW,max_retries=0)
            first,snap=await module.collect_airflow_api_observations("http://owned-fixture.invalid",**kw)
            second,_=await module.collect_airflow_api_observations("http://owned-fixture.invalid",**kw)
            emitted.append(sum(e.event_id.startswith("af-retry-") for e in first))
            repeated.append(sum(e.event_id.startswith("af-retry-") for e in second))
            complete.append(snap.get("task_probe_status","UNREPORTED"))
    if len(set(emitted))!=1 or len(set(repeated))!=1:
        raise ValueError("unstable fixture result")
    return dict(trials=rounds,new_retry_facts_first_poll=emitted[0],new_retry_facts_second_poll=repeated[0],
                task_requests_per_trial=len(offsets)/rounds,
                all_requests_per_trial=len(calls)/rounds,
                first_offsets=offsets[:len(offsets)//rounds],completion_status=complete[0])


async def cancellation(module):
    abort=True
    async def handler(req):
        if req.url.path=="/health":
            return httpx.Response(200,json={"metadatabase":{"status":"healthy"},"scheduler":{"status":"healthy"}})
        if req.url.path=="/api/v1/pools" and abort:
            raise asyncio.CancelledError
        if req.url.path=="/api/v1/pools":
            return httpx.Response(200,json={"pools":[],"total_entries":0})
        if req.url.path.endswith("dagRuns"):
            return httpx.Response(200,json={"dag_runs":[]})
        return httpx.Response(404)
    state=module.CollectorState()
    kw=dict(tenant="controlled",source="af",state=state,now=NOW,max_retries=0)
    with patch.object(module,"_collector_http_client",_factory(handler)):
        try:
            await module.collect_airflow_api_observations("http://owned-fixture.invalid",**kw)
        except asyncio.CancelledError:
            pass
        else:
            raise ValueError("cancellation not propagated")
        poisoned=len(state.seen_event_ids)
        false_freshness="af" in state.last_success_by_source
        abort=False
        facts,_=await module.collect_airflow_api_observations("http://owned-fixture.invalid",**kw)
        scheduler=any(e.asset=="airflow-scheduler" for e in facts)
    return dict(remembered_ids_without_return=poisoned,freshness_advanced_without_return=false_freshness,
                scheduler_fact_on_retry=scheduler)


async def provider_scope(module):
    def handler(req):
        if req.url.path=="/health":
            return httpx.Response(200,json={"metadatabase":{"status":"healthy"},"scheduler":{"status":"healthy"}})
        if req.url.path=="/api/v1/pools":
            return httpx.Response(200,json={"pools":[],"total_entries":0})
        if req.url.path.endswith("dagRuns"):
            return httpx.Response(200,json={"dag_runs":[{"dag_id":"d","dag_run_id":"r","state":"success"}]})
        return httpx.Response(200,json={"task_instances":[_task("overlap",-1,2)],"total_entries":1})
    state=module.CollectorState()
    results={}
    cross_tenant_rejected=False
    with patch.object(module,"_collector_http_client",_factory(handler)):
        for src in ("provider-a","provider-b"):
            ev,_=await module.collect_airflow_api_observations(
                "http://owned-fixture.invalid",tenant="controlled",source=src,state=state,now=NOW,max_retries=0)
            results[src]=dict(run_facts=sum(e.event_id.startswith("af-run-") for e in ev),
                              retry_facts=sum(e.event_id.startswith("af-retry-") for e in ev))
        try:
            await module.collect_airflow_api_observations(
                "http://owned-fixture.invalid",tenant="another-tenant",source="provider-a",
                state=state,now=NOW,max_retries=0)
        except ValueError:
            cross_tenant_rejected=True
    return dict(provider_results=results,cross_tenant_reuse_rejected=cross_tenant_rejected)


async def run(baseline,output):
    results={}
    for name,module in (("incumbent",baseline),("corrected",candidate)):
        with tempfile.TemporaryDirectory() as tmp:
            log_result=logs(module,Path(tmp))
        start=time.process_time(); wall=time.perf_counter()
        tasks=await task_trials(module,ROUNDS)
        cpu=time.process_time()-start; elapsed=time.perf_counter()-wall
        tracemalloc.start()
        try:
            traced=await task_trials(module,1)
            peak=tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        if traced["new_retry_facts_first_poll"]!=tasks["new_retry_facts_first_poll"]:
            raise ValueError("replay result diverged")
        results[name]=dict(logs=log_result,task_trials=tasks,cancellation=await cancellation(module),
                           provider_scope=await provider_scope(module),
                           task_trials_cpu_s=cpu,task_trials_wall_s=elapsed,one_traced_python_allocation_peak_bytes=peak)
    body=dict(scope="owned files and in-memory MockTransport only; mechanism not field accuracy",
              baseline_commit=BASELINE,baseline_source_sha256=BASELINE_SHA,
              candidate_source_sha256=sha(Path(candidate.__file__)),judge_sha256=sha(Path(__file__)),
              results=results,external_actions=False,production_acceptance=False)
    with output.open("x",encoding="utf8") as f:
        json.dump(body,f,indent=2,sort_keys=True,allow_nan=False)
    print(json.dumps(results,indent=2))


if __name__=="__main__":
    if len(sys.argv)!=3:
        raise SystemExit("specify exact baseline source file and fresh receipt path")
    asyncio.run(run(load_baseline(Path(sys.argv[1])),Path(sys.argv[2])))
