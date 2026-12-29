"""Controlled native transaction evidence proof and resource comparison only."""

import argparse
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import gc
import hashlib
import json
from pathlib import Path
import random
import statistics
import subprocess
import sys
import time
import tracemalloc
import types

from backend import security_app_finance as current
from backend.agentic_defense import AgenticDefenseControlPlane
from backend.evaluation.banking_reference_env import build_banking_qualification_fixtures

BASE = "9ff4ce44772fbe595a256c0bdb092697703a6acc"
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def old_module():
    raw = subprocess.check_output(["git", "show", BASE + ":backend/security_app_finance.py"])
    module = types.ModuleType("_old_finance")
    sys.modules[module.__name__] = module
    exec(compile(raw, module.__name__, "exec"), module.__dict__)
    return module, hashlib.sha256(raw).hexdigest()


def record(i, amount, *, doc="scheduled_payroll", peer="p", mfa=True, when=None):
    raw = dict(
        txn_id=f"t{i}", tenant="w5", account_hash="a", counterparty_hash=peer,
        session_id="s", principal_hash="u", amount=float(amount), currency="USD",
        channel="api", txn_type="transfer", mfa_verified=mfa, documented_exception=doc,
        expected_ledger_delta=-float(amount), observed_ledger_delta=-float(amount), sequence_no=i+1,
        observed_at=when if when is not None else NOW-timedelta(minutes=4)+timedelta(seconds=i),
    )
    return current.FinancialTransactionObservation(**raw, integrity_sha256=current.compute_transaction_integrity_digest(raw))


def run(module, rows):
    # Strict frozen class revalidation requires matching instances; preserve
    # the entire logical wire row and its existing integrity digest.
    if module is not current:
        old = [module.FinancialTransactionObservation.model_validate(r.model_dump(mode="python")) for r in rows]
        assert all(a.model_dump(mode="json") == b.model_dump(mode="json") for a,b in zip(rows,old,strict=True))
        rows = old
    return module.analyze_financial_transactions(tenant="w5", investigation_id="volume-proof", transactions=rows)


def report(rows, output):
    result, agent = output
    lookup = {current.transaction_ref(r):r for r in rows}
    cites = next((c["citations"] for c in agent.counterevidence
                  if c["detail"] == "documented_legitimate_activity_with_mfa_and_reconciliation"), [])
    cited = [lookup[c] for c in cites]
    return dict(status=agent.execution_status, confidence=agent.confidence,
                missing=list(agent.missing_information), findings=len(result["findings"]),
                legitimate=result["legitimate_unusual_preserved"], witness=len(cited),
                amount_sum=str(sum((Decimal(str(r.amount)) for r in cited),Decimal(0))),
                distinct_counterparties=len({r.counterparty_hash for r in cited}),
                effect_authorized=result["effect_authorized"])


def oracle(rows):
    # Independent brute inclusion over each actual elapsed-clock window.
    # For all positive amounts, largest25 exactly maximizes any <=25 sum.
    for i,end in enumerate(rows):
        active = [r for r in rows[:i+1] if timedelta(0) <= end.observed_at-r.observed_at <= timedelta(minutes=5)]
        count = len(active) >= 6 and len({r.counterparty_hash for r in active}) >= 4
        highest = sorted((Decimal(str(r.amount)) for r in active), reverse=True)[:25]
        if count or sum(highest, Decimal(0)) >= Decimal(50000):
            return True
    return False


def valid_cited_witness(rows, refs):
    if not refs or len(set(refs)) != len(refs) or len(refs) > 25:
        return False
    lookup = {current.transaction_ref(r):r for r in rows}
    picked = [lookup[ref] for ref in refs]
    if max(r.observed_at for r in picked)-min(r.observed_at for r in picked) > timedelta(minutes=5):
        return False
    return ((len(picked)>=6 and len({r.counterparty_hash for r in picked})>=4)
            or sum((Decimal(str(r.amount)) for r in picked),Decimal(0))>=Decimal(50000))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("output",type=Path)
    args = ap.parse_args()
    if args.output.exists():
        raise ValueError("new receipt required")
    prior, pin = old_module()
    low = [record(i,1950) for i in range(26)]
    scenarios = {
        "unqualified_money": [record(0,30000,doc="none"),record(1,30000,doc="none")],
        "high_amount_after_25": [record(i,1) for i in range(26)]+[record(26,50000)],
        "new_peers_after_25": [record(i,1) for i in range(25)]+[record(i,1,peer=f"p{i}") for i in range(25,28)],
        "unprovable_bounded_amount": low,
        "later_qualified_amount": [*low,record(26,4000)],
    }
    proof = {name:dict(before=report(rows,run(prior,rows)),after=report(rows,run(current,rows)))
             for name,rows in scenarios.items()}
    ext=AgenticDefenseControlPlane().investigate_omega_x(tenant="w5",events=[],
            financial_transactions=scenarios["unqualified_money"],until=NOW)
    proof["native_extended_after"]={
        "execution_status":ext["agent_outputs"]["financial_transaction_intelligence"]["execution_status"],
        "missing":ext["agent_outputs"]["financial_transaction_intelligence"]["missing_information"],
        "effect_authorized":ext["effect_authorized"],
    }
    existing=[]
    for case in build_banking_qualification_fixtures(tenant="w5",until=NOW):
        rows = case.financial_transactions
        if rows:
            a,b=run(prior,rows),run(current,rows)
            existing.append({"family":case.family,"records":len(rows),"payload_exact":a[0]==b[0],
                "role_except_elapsed_exact":a[1].model_dump(exclude={"duration_ms"})==b[1].model_dump(exclude={"duration_ms"})})
    rng = random.Random(281375)
    oracle_mismatch=[]
    previous_invalid_witness=0
    expected_qualified=0
    denied_exact=[]
    for case in range(96):
        n=rng.randrange(1,72); peers=rng.randrange(1,8); clock=NOW-timedelta(hours=1)
        rows=[]
        for i in range(n):
            clock+=timedelta(seconds=rng.randrange(0,24))
            rows.append(record(i,rng.choice((1,100,1000,1750,1950,2300,5000,10000)),
                               peer=f"p{rng.randrange(peers)}",when=clock))
        expected=oracle(rows)
        expected_qualified+=int(expected)
        old=prior._activity_windows(rows)
        new=current._activity_windows(rows)
        if old[1] and not valid_cited_witness(rows,old[1]):
            previous_invalid_witness+=1
        if bool(new[1])!=expected or (new[1] and not valid_cited_witness(rows,new[1])):
            oracle_mismatch.append(case)
        if case<32:
            # Reuse exact data but make a subset explicitly denied with no
            # documented exception. Compare all suspicious citations, not a
            # fabricated fraud-label score.
            altered=[record(i,r.amount,doc="none",mfa=(i%5!=0),peer=r.counterparty_hash,when=r.observed_at)
                     for i,r in enumerate(rows)]
            denied_exact.append(prior._activity_windows(altered)[0]==current._activity_windows(altered)[0])
    res={}
    for regime in ("unprovable","known_valid_early"):
        rows=[record(i,60000 if regime=="known_valid_early" and i==0 else 200,
                     when=NOW-timedelta(minutes=4)+timedelta(milliseconds=i*10))
              for i in range(10000)]
        calls={"old":lambda:prior._activity_windows(rows),"new":lambda:current._activity_windows(rows)}
        times={n:[] for n in calls};peaks={};results={}
        for i in range(3):
            for name in (("old","new") if i%2==0 else ("new","old")):
                start=time.process_time_ns()
                results[name]=calls[name]()
                times[name].append((time.process_time_ns()-start)/1e6)
        for name in calls:
            gc.collect();tracemalloc.start();calls[name]()
            peaks[name]=tracemalloc.get_traced_memory()[1];tracemalloc.stop()
        res[regime]=dict(identical_result=results["old"]==results["new"],
                         methods={k:dict(cpu_samples_ms=times[k],median_cpu_ms=statistics.median(times[k]),
                                         traced_peak_bytes=peaks[k]) for k in calls})
    with args.output.open("x") as f:
        json.dump(dict(
            scope="controlled local transaction evidence semantics, existing banking reference fixtures and proof oracle; no real fraud labels, money or action",
            base=BASE, baseline_source_sha256=pin,
            candidate_source_sha256=hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest(),
            correction=proof, existing_banking_fixture_comparisons=existing,
            independent_legitimate_oracle=dict(seed=281375,cases=96,expected_any_bounded_proof=expected_qualified,
                mismatches=oracle_mismatch,legacy_invalid_cited_witnesses=previous_invalid_witness),
            existing_denied_witness_differential={"cases":32,"all_suspicious_citations_exact":all(denied_exact),
                                               "actual_matches":sum(denied_exact)},
            resource_10k_direct_kernel=res,
            limitations="Local hypothetical digest-checked observations and controlled proofs, not truth of bank receipts or fraud accuracy. Single-core CPU/traced memory not process RSS or live serving. No effects, financial actions, protected samples, threshold change or runtime authority."
        ),f,indent=2,allow_nan=False)
        f.write("\n")


if __name__=="__main__":
    main()
