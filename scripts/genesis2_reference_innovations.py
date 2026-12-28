"""Local-innovation set diagnosis over reference/incident observed spans.

Unlike request-family spectra, this research comparator can use partial traces
without fabricating a root outcome. It matches actual service, operation, and
observed-child coverage; local evidence is not proof of an intervention.
"""
from __future__ import annotations

import itertools
import math
import time
from collections import Counter, defaultdict
from statistics import mean

from backend.evaluation.observation_bounds import observed_rate_bounds
from backend.evaluation.observed_spans import observe_spans, overlap_us
from scripts.genesis2_trace_sets import (
    AMBIGUITY_MARGIN,
    BLOCK_SECONDS,
    MAX_ROOTS,
    MAX_SEARCH_CANDIDATES,
    latency_limit,
)

MIN_REF_TRACES = 8
MIN_INCIDENT_TRACES = 10
MIN_PHASE_BLOCKS = 3
MIN_EXCESS = .18
MIN_WITNESS_BLOCKS = 2
ROOT_COMPLEXITY = .15


def by_trace(obs):
    out=defaultdict(list)
    for key in obs.spans:
        out[key[0]].append(key)
    return out


def stratum(obs,key):
    span=obs.spans[key]
    return span[0],span[2],obs.child_wall_us.get(key,0.0)>0


def own_duration(obs,key):
    return max(0.0,obs.spans[key][4]-obs.child_wall_us.get(key,0.0))


def calibrate(obs,groups):
    """Earlier two thirds of trace starts; one max per matched channel/trace."""
    ordered=sorted(groups,key=lambda tid:(min(obs.spans[key][3] for key in groups[tid]),tid))
    split=2*len(ordered)//3
    own=defaultdict(list)
    total=defaultdict(list)
    for tid in ordered[:split]:
        per_own=defaultdict(float)
        per_total=defaultdict(float)
        for key in groups[tid]:
            k=stratum(obs,key)
            per_own[k]=max(per_own[k],own_duration(obs,key))
            per_total[k]=max(per_total[k],obs.spans[key][4])
        for key,value in per_own.items():
            own[key].append(value)
        for key,value in per_total.items():
            total[key].append(value)
    return ({key:q for key,values in own.items() if (q:=latency_limit(values)) is not None},
            {key:q for key,values in total.items() if (q:=latency_limit(values)) is not None},
            ordered[split:])


def observe_rates(obs,groups,trace_ids,self_limits,*,retain_positive=False, missing_status_bounds=False, witness_blocks=None):
    """For each (service, op, child-observed, family), one vote per trace.

    Historical mode uses known statuses only, including a known sibling in a
    mixed-status request. Explicit bounds mode records unknown trial outcomes
    rather than labeling that request negative. Explicit local errors remain
    weak observations: unobserved descendants cannot be ruled out.
    """
    rates=defaultdict(lambda:defaultdict(lambda: [0,0,0] if missing_status_bounds else [0,0]))
    witnesses=defaultdict(lambda:defaultdict(set))
    for tid in trace_ids:
        grouped=defaultdict(list)
        for key in groups[tid]:
            grouped[stratum(obs,key)].append(key)
        for channel,keys in grouped.items():
            block=int(min(obs.spans[k][3] for k in keys)//BLOCK_SECONDS)
            known=[k for k in keys if obs.spans[k][5] is not None]
            errors=[k for k in known if obs.spans[k][5] is True and k not in obs.overlapping_failed_child]
            outcomes=[]
            if missing_status_bounds:
                # A known negative sibling cannot clear unknown outcomes in
                # the same request stratum. Positive witnessed errors are
                # real observations; otherwise any unknown makes the trial
                # unresolved, even if another sibling is known successful.
                unknown = not errors and len(known) < len(keys)
                outcomes.append(((*channel,"explicit_local_error"),errors,unknown))
            elif known:
                outcomes.append(((*channel,"explicit_local_error"),errors,False))
            limit=self_limits.get(channel)
            if limit is not None:
                unusual=[k for k in keys if own_duration(obs,k)>limit]
                outcomes.append(((*channel,"exclusive_time"),unusual,False))
            for family,positive_keys,unknown in outcomes:
                count=rates[family][block]
                count[0]+=bool(positive_keys)
                count[1]+=1
                if missing_status_bounds:
                    count[2]+=bool(unknown)
                if positive_keys and retain_positive:
                    witnesses[family][tid].update(positive_keys)
                    if witness_blocks is not None:
                        witness_blocks[family,tid] = block
    return rates,witnesses


def contrast_rates(normal,incident,*,missing_status_bounds=False, qualifying_blocks=None):
    """Equal-block rate contrasts, interpreted descriptively, no iid claim.

    Opt-in bounds compare incident lower and normal upper possible observed
    event rates. They are not bounds for unobserved request opportunities.
    """
    comparable=defaultdict(list)
    above_blocks = {}
    for key in normal.keys() & incident.keys():
        ref,post=normal[key],incident[key]
        if len(ref)<MIN_PHASE_BLOCKS or len(post)<MIN_PHASE_BLOCKS:
            continue
        if sum(v[1] for v in ref.values())<MIN_REF_TRACES or sum(v[1] for v in post.values())<MIN_INCIDENT_TRACES:
            continue
        if missing_status_bounds:
            # Compare worst-case reference and best-supported positive
            # incident rates on the same actually observed opportunities.
            # These deterministic bounds do not address entirely missing
            # spans/requests or establish a causal confidence interval.
            ref_bounds = [observed_rate_bounds(a,b-u,b) for a,b,u in ref.values()]
            post_bounds = [observed_rate_bounds(a,b-u,b) for a,b,u in post.values()]
            if any(v is None for v in (*ref_bounds,*post_bounds)):
                continue
            ref_rate = [v[1] for v in ref_bounds]
            post_rate = [v[0] for v in post_bounds]
        else:
            ref_rate=[a/b for a,b in ref.values()]
            post_rate=[a/b for a,b in post.values()]
        floor=sorted(ref_rate)[math.ceil(.9*len(ref_rate))-1]
        if qualifying_blocks is None:
            above=sum(v>=floor+.10 for v in post_rate)
        else:
            qualifying = frozenset(b for b,v in zip(post,post_rate) if v>=floor+.10)
            above=len(qualifying)
            above_blocks[key]=qualifying
        excess=mean(post_rate)-mean(ref_rate)
        comparable[key[0]].append((key,excess,above,len(ref),len(post),mean(ref_rate),mean(post_rate)))
    strong={}
    for service,rows in comparable.items():
        # Fixed multiplicity caution, not calibrated p-values or protected selection.
        threshold=MIN_EXCESS+.02*math.log1p(len(rows))
        qualified=[row for row in rows if row[1]>=threshold and row[2]>=MIN_WITNESS_BLOCKS]
        if qualified:
            strong[service]=sorted(qualified,key=lambda r:(-r[1],-r[2],r[0]))
            if qualifying_blocks is not None:
                qualifying_blocks.update({row[0]: above_blocks[row[0]] for row in qualified})
    return comparable,strong


def path_receipts(obs,strong_keys,witnesses,total_limits,roots):
    edge_traces=defaultdict(set)
    stops=Counter()
    for key in strong_keys:
        if key[0] not in roots:
            continue
        for tid,span_keys in witnesses.get(key,{}).items():
            for start in span_keys:
                current=start
                visited={current}
                while obs.spans[current][1]:
                    child=obs.spans[current]
                    parent_key=(tid,child[1])
                    if parent_key not in obs.spans or parent_key in visited:
                        stops["missing_parent"]+=1
                        break
                    parent=obs.spans[parent_key]
                    a,b=overlap_us(parent,child[3],child[4])
                    if b<=a:
                        stops["nonoverlap"]+=1
                        break
                    limit=total_limits.get(stratum(obs,parent_key))
                    symptomatic=parent[5] is True or (limit is not None and parent[4]>limit)
                    if not symptomatic:
                        stops["no_observed_ancestor_symptom"]+=1
                        break
                    if parent[0]!=child[0]:
                        edge_traces[child[0],parent[0]].add(tid)
                    current=parent_key
                    visited.add(current)
    edges=sorted(k for k,v in edge_traces.items() if len(v)>=2)
    return edges,dict(stops),sum(len(edge_traces[e]) for e in edges)


def infer_reference_sets(normal_rows,incident_rows,candidates,*,require_observed_status_bounds=False):
    started=time.process_time()
    normal=observe_spans(normal_rows)
    incident=observe_spans(incident_rows)
    ngroups,igroups=by_trace(normal),by_trace(incident)
    own,total,ref_ids=calibrate(normal,ngroups)
    witness_blocks = {} if require_observed_status_bounds else None
    qualifying_blocks = {} if require_observed_status_bounds else None
    nrates,_=observe_rates(normal,ngroups,ref_ids,own,missing_status_bounds=require_observed_status_bounds)
    irates,iwitness=observe_rates(incident,igroups,igroups,own,retain_positive=True,
                                  missing_status_bounds=require_observed_status_bounds,witness_blocks=witness_blocks)
    matched,strong=contrast_rates(nrates,irates,missing_status_bounds=require_observed_status_bounds,
                                  qualifying_blocks=qualifying_blocks)
    if require_observed_status_bounds:
        # A strong whole-stratum anomaly does not turn every background
        # positive trace into an exclusive evidence receipt. Credit only
        # blocks that actually exceed the conservative reference floor.
        iwitness = {family: {tid: keys for tid,keys in by_tid.items()
                             if witness_blocks[family,tid] in qualifying_blocks.get(family,())}
                    for family,by_tid in iwitness.items()}
    roster=set(candidates)
    strong={s:rows for s,rows in strong.items() if s in roster}
    strength={s:max((r[1] for r in strong.get(s,())),default=0.0) for s in candidates}
    ranking=sorted(candidates,key=lambda s:(-strength[s],s))
    supported=[s for s in ranking if s in strong]
    independent=supported if len(supported)<=MAX_ROOTS else []
    witness_sets={s:frozenset(tid for row in strong[s] for tid in iwitness.get(row[0],{})) for s in supported}
    all_witness=set().union(*witness_sets.values()) if witness_sets else set()
    beam=supported[:MAX_SEARCH_CANDIDATES]
    candidates_sets=[]
    for k in range(1,min(MAX_ROOTS,len(beam))+1):
        for members in itertools.combinations(beam,k):
            union=set().union(*(witness_sets[s] for s in members))
            # Each root must add observed local witnesses not explained by other
            # members. Two services in the same witness traces remain ambiguous.
            if k>1 and any(len(witness_sets[s]-set().union(*(witness_sets[o] for o in members if o!=s)))
                           < .05 * len(all_witness) for s in members):
                continue
            objective=len(union)/max(1,len(all_witness)) -ROOT_COMPLEXITY*k + .15*sum(strength[s] for s in members)
            candidates_sets.append((objective,tuple(sorted(members))))
    candidates_sets.sort(key=lambda x:(-x[0],len(x[1]),x[1]))
    best=candidates_sets[0] if candidates_sets and candidates_sets[0][0]>0 else None
    alternatives=[v for v in candidates_sets if best and best[0]-v[0]<=AMBIGUITY_MARGIN]
    equivalent_outside=best is not None and any(
        witness_sets[a]==witness_sets[b] and abs(strength[a]-strength[b])<=AMBIGUITY_MARGIN
        for a in best[1] for b in supported[MAX_SEARCH_CANDIDATES:])
    ambiguous=len(alternatives)>1 or equivalent_outside
    selected=list(best[1]) if best and not ambiguous else []
    all_strong_keys={row[0] for items in strong.values() for row in items}

    def describe(roots,rank):
        edges,stops,support=path_receipts(incident,all_strong_keys,iwitness,total,roots)
        return {"ranking":rank,"roots":roots,"abstain":not roots,"plausible_edges":edges,
                "plausible_nodes": sorted(set(roots)|{n for e in edges for n in e}),
                "path_stops":stops,"path_witness_count":support,"cpu_s":None}

    result={
        "reference_independent_set":describe(independent,ranking),
        "reference_joint_set":describe(selected,sorted(candidates,key=lambda s:(s not in selected,-strength[s],s)))
              |{"ambiguous":ambiguous,"close_hypothesis_count":len(alternatives),
                "alternatives":[list(x[1]) for x in alternatives[:8]]},
    }
    result["diagnostic"]={
        "normal_reference_traces":len(ref_ids),"incident_traces":len(igroups),
        "normal_observed_spans":normal.counts,"incident_observed_spans":incident.counts,
        "calibrated_exclusive_strata":len(own),"calibrated_total_strata":len(total),
        "matched_strata":sum(map(len,matched.values())),"strong_services":len(strong),
        "strong_strata":sum(map(len,strong.values())),"unique_local_witness_traces":len(all_witness),
        "search_candidates_before_cap":len(supported),"joint_hypotheses":len(candidates_sets),
        "independent_budget_overflow":len(supported)>MAX_ROOTS,
        "cpu_s":time.process_time()-started,
    }
    return result
