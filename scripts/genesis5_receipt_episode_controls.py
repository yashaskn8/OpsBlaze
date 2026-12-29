"""Seven prespecified known-score lifecycle counterexamples; not field metrics."""
from __future__ import annotations

from hashlib import file_digest
import json
from pathlib import Path
import sys
import time


from backend.evaluation.receipt_episode_gate import EpisodePolicy, ReceiptEpisodeGate
from backend.timeseries_intelligence import HysteresisAlertGate

POLICY=EpisodePolicy("controlled.epoch",1_000_000,5.)
ARMS=("legacy_cooldown72","legacy_cooldown0","receipt_gate")
GAP=[(0,8.),*[(i,0.) for i in range(1,4)],*[(i,0.) for i in range(9,12)],(12,8.)]
CASES=(
    ("distinct_verified_recovery",[(0,8.),*[(i,0.) for i in range(1,7)],(7,100.),(8,9.)],[(0,1),(7,9)]),
    ("retry_is_one_observation",[(0,8.)]+[(1,0.)]*6+[(2,9.)],[(0,3)]),
    ("gap_same_incident",GAP,[(0,13)]),
    ("gap_hidden_new_incident",GAP,[(0,1),(12,13)]),
    ("chatter_with_confirmed_quiet",[(0,8.),*[(i,0.) for i in range(1,7)],(7,8.),
                                     *[(i,0.) for i in range(8,14)],(14,8.)],[(0,15)]),
    ("explicit_missing_interrupts_recovery",[(0,8.),*[(i,0.) for i in range(1,4)],
                                             (4,None),*[(i,0.) for i in range(5,8)],(8,8.)],[(0,9)]),
    ("benign_two_high_excursions",[(0,8.),*[(i,0.) for i in range(1,7)],(7,8.)],[]),
)


def predict(arm,rows):
    starts,closes,accepted,unknown=[],[],0,0
    if arm=="receipt_gate":
        g=ReceiptEpisodeGate(POLICY)
        for slot,v in rows:
            end=slot*POLICY.cadence_us
            d=g.observe(end,end+10,end+20,v)
            accepted+=d.accepted
            unknown+=d.accepted and not d.available
            if d.opened_ordinal is not None:
                starts.append(slot)
            if d.closed_ordinal is not None:
                closes.append(slot)
    else:
        g=HysteresisAlertGate(5.,release_k=6,cooldown=72 if arm=="legacy_cooldown72" else 0)
        active=False
        for slot,v in rows:
            if v is None:
                unknown+=1
                continue  # legacy has no unavailable marker; cannot advance state
            accepted+=1
            nxt=g.update(v)
            if nxt and not active:
                starts.append(slot)
            elif active and not nxt:
                closes.append(slot)
            active=nxt
    return starts,closes,accepted,unknown


def grade(rows,events,starts,closes,accepted,unknown):
    hits=duplicates=outside=0
    delays=[]
    for a,b in events:
        inside=[i for i in starts if a<=i<b]
        if inside:
            hits+=1
            duplicates+=len(inside)-1
            delays.append(inside[0]-a)
    outside=sum(not any(a<=i<b for a,b in events) for i in starts)
    assert len(starts)==hits+duplicates+outside
    known={slot for slot,v in rows if v is not None}
    roster={slot for slot,_ in rows}
    span=rows[-1][0]-rows[0][0]+1
    complete=sum(all(i in known for i in range(a,b)) for a,b in events)
    false_recovery=sum(any(a<=i<b for a,b in events) for i in closes)
    return dict(events=len(events),complete_observation_events=complete,hits=hits,misses=len(events)-hits,
                outside_starts=outside,duplicate_starts=duplicates,all_starts=len(starts),start_slots=starts,
                false_recoveries=false_recovery,close_slots=closes,hit_delays_samples=delays,
                received_rows=len(rows),duplicate_receipts=len(rows)-len(roster),
                known_unique_slots=len(known),unknown_or_absent_slots=span-len(known),
                accepted_updates=accepted,explicit_unknown_markers=unknown)


def digest(p):
    with p.open("rb") as f:
        return file_digest(f,"sha256").hexdigest()


def run(output):
    result={}
    for arm in ARMS:
        case_results={name:grade(rows,events,*predict(arm,rows)) for name,rows,events in CASES}
        total={k:sum(c[k] for c in case_results.values()) for k in (
            "events","complete_observation_events","hits","misses","outside_starts","duplicate_starts","all_starts",
            "false_recoveries","received_rows","duplicate_receipts","known_unique_slots","unknown_or_absent_slots",
            "accepted_updates","explicit_unknown_markers")}
        total["strict_f1"]=2*total["hits"]/(total["events"]+total["all_starts"])
        # Timing repetitions are not new evaluation episodes.
        before=time.process_time(); wall=time.perf_counter()
        for _ in range(1000):
            for _,rows,_ in CASES:
                predict(arm,rows)
        total.update(cpu_seconds_1000_replays=time.process_time()-before,wall_seconds_1000_replays=time.perf_counter()-wall)
        result[arm]={"aggregate":total,"cases":case_results}
    proof=dict(scope="controlled score-space lifecycle counterexamples, not anomaly detection accuracy",
               protocol_sha256=digest(Path("docs/engineering/titan_genesis_v/W4_RECEIPT_EPISODE_PROTOCOL.md")),
               candidate_sha256=digest(Path("backend/evaluation/receipt_episode_gate.py")),
               grader_sha256=digest(Path(__file__)),results=result,promotion_eligible=False,
               real_world_effect_authorized=False)
    with output.open("x",encoding="utf8") as f:
        json.dump(proof,f,indent=2,sort_keys=True,allow_nan=False)
    print(json.dumps({k:v["aggregate"] for k,v in result.items()},indent=2))


if __name__=="__main__":
    if len(sys.argv)!=2:
        raise SystemExit("require fresh output path")
    run(Path(sys.argv[1]))
