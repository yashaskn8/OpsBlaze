"""Partial identification of observed call-edge error changes.

This aggregate algebra is an offline candidate evidence contract, not a
causal graph or a root-localization proof. A child span can be a propagated
symptom. Missing outcomes are assigned adversarially, not converted to zero.
"""

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from typing import Any


@dataclass(frozen=True)
class EdgeContrast:
    caller: str
    callee: str
    pre_calls: int
    post_calls: int
    pre_errors: int
    post_errors: int
    pre_possible_unknown: int
    post_possible_unknown: int
    lower_delta_numerator: int
    lower_delta_denominator: int

    def lower_delta(self) -> Fraction:
        return Fraction(self.lower_delta_numerator, self.lower_delta_denominator)

    def as_evidence(self) -> dict[str, Any]:
        return {**vars(self), "lower_error_fraction_increase": round(float(self.lower_delta()), 6),
                "interpretation": "observed_direct_child_error_contrast_not_causal_direction"}


@dataclass(frozen=True)
class QualifiedEdges:
    contrasts: tuple[EdgeContrast, ...] = ()
    observed_link_count: int = 0
    insufficient_or_unidentified_count: int = 0
    status: str = "NO_QUALIFIED_EDGE_SOURCE"


def _count(value):
    return type(value) is int and 0 <= value <= 500_000


def _phase(row, prefix):
    total, known, errors = (row.get(prefix+s) for s in ("_spans","_known_statuses","_errors"))
    if not all(_count(x) for x in (total,known,errors)) or not errors <= known <= total:
        return None
    return total, known, errors


def qualified_edge_contrasts(trace: dict[str, Any] | None, candidates: list[str]) -> QualifiedEdges:
    """Identify an increase only if every assignment of unknown edge outcomes agrees.

    The parent-child extractor counts each retained child once at most. For an
    edge of n calls with e known errors, the maximum unknown calls on that edge
    is min(n-e, all unknown statuses of its callee in the same phase). A lower
    bound on the change is post_err/post_n - (pre_err+pre_unknown_max)/pre_n.
    The bound is exact for the declared marginals, conservative when other
    supports constrain the missingness. It is not a confidence interval.
    """
    if not isinstance(trace, dict):
        return QualifiedEdges()
    counters, stats = trace.get("observation_counts"), trace.get("service_stats")
    if (not isinstance(counters, dict) or type(counters.get("row_budget_reached")) is not int
            or counters["row_budget_reached"] != 0 or not isinstance(stats, dict)
            or not _count(trace.get("total_spans_processed"))):
        return QualifiedEdges(status="INCOMPLETE_OR_UNMEASURED_TRACE_ROSTER")
    scanned, unique = counters.get("rows_read"), counters.get("unique_observed_spans")
    if (not _count(scanned) or not _count(unique)
            or not trace["total_spans_processed"] <= unique <= scanned
            or any(not _count(counters.get(k)) or counters[k] > scanned
                   for k in ("invalid_rows", "identical_replays", "conflicting_identities",
                             "cyclic_identities", "nonoverlapping_parent_links"))):
        return QualifiedEdges(status="INCONSISTENT_TRACE_ROSTER")
    phase_rows = {}
    total = 0
    for name,row in stats.items():
        if not isinstance(name,str) or not isinstance(row,dict):
            return QualifiedEdges(status="INCONSISTENT_TRACE_ROSTER")
        pre,post = _phase(row,"pre"),_phase(row,"post")
        if pre is None or post is None:
            return QualifiedEdges(status="UNAVAILABLE_EXACT_STATUS_DENOMINATORS")
        phase_rows[name] = pre,post
        total += pre[0]+post[0]
    if total != trace["total_spans_processed"]:
        return QualifiedEdges(status="INCONSISTENT_TRACE_ROSTER")
    raw_links,raw_edges = trace.get("edges"),trace.get("edges_v2")
    if (not isinstance(raw_links,(tuple,list)) or not isinstance(raw_edges,(tuple,list))
            or len(raw_links)>500_000 or len(raw_edges)>500_000):
        return QualifiedEdges(status="INVALID_EDGE_ROSTER")
    links = set()
    roster = set(candidates)
    for link in raw_links:
        if (not isinstance(link,(tuple,list)) or len(link)!=2
                or not all(isinstance(s,str) and s for s in link)):
            return QualifiedEdges(status="INVALID_EDGE_ROSTER")
        if link[0]!=link[1] and link[0] in roster and link[1] in roster:
            links.add(tuple(link))
    rows = {}
    all_incoming = defaultdict(lambda: [0,0,0,0])
    all_pairs = {}
    for row in raw_edges:
        if not isinstance(row,dict):
            return QualifiedEdges(status="INVALID_EDGE_ROSTER")
        caller,callee = row.get("caller"),row.get("callee")
        if not all(isinstance(i,str) and i for i in (caller,callee)) or caller==callee:
            return QualifiedEdges(status="INVALID_EDGE_ROSTER")
        key = caller,callee
        vals = tuple(row.get(k) for k in ("pre_calls","post_calls","pre_err_calls","post_err_calls"))
        if not all(_count(v) for v in vals) or vals[2]>vals[0] or vals[3]>vals[1]:
            return QualifiedEdges(status="INCONSISTENT_EDGE_COUNTS")
        if key in all_pairs:
            if all_pairs[key]!=vals:
                return QualifiedEdges(status="CONFLICTING_EDGE_COUNTS")
            continue
        all_pairs[key] = vals
        if callee not in phase_rows:
            return QualifiedEdges(status="UNBOUND_CALLEE_STATUS_ROSTER")
        if key in links:
            rows[key] = vals
        elif caller in roster and callee in roster:
            return QualifiedEdges(status="UNBOUND_EDGE_ROSTER")
        for i,v in enumerate(vals):
            all_incoming[callee][i] += v
    # Across unique incoming parent identities, edge child counts and their
    # observed errors cannot exceed a callee's total phase supports. This also
    # prevents borrowing its known status count across conflicting aggregates.
    for callee,(pn,qn,pe,qe) in all_incoming.items():
        (pt,_,per),(qt,_,qer) = phase_rows[callee]
        if (pn>pt or qn>qt or pe>per or qe>qer or pn-pe>pt-per or qn-qe>qt-qer):
            return QualifiedEdges(status="INCONSISTENT_CALLEE_EDGE_TOTALS")
    measured = []
    for (caller,callee),(pn,qn,pe,qe) in sorted(rows.items()):
        if min(pn,qn)<5 or qe<3:
            continue
        (pt,pk,_),(qt,qk,_) = phase_rows[callee]
        pu = min(pt-pk,pn-pe)
        qu = min(qt-qk,qn-qe)
        numerator = qe*pn-(pe+pu)*qn
        denominator = pn*qn
        # This is a fixed effect-size and observation-support criterion,
        # deliberately not a repeated independent-sample significance test.
        if 20*numerator >= 3*denominator:
            measured.append(EdgeContrast(caller,callee,pn,qn,pe,qe,pu,qu,numerator,denominator))
    return QualifiedEdges(tuple(measured),len(links),len(links)-len(measured),
                          "OBSERVED_EDGE_CONTRASTS_NOT_CAUSAL_PATHS")
