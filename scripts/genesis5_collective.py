"""Offline, case-conditioned continuous evidence fusion. No authority or runtime hook.

Six per-second COUNTS, ordered log rows, adverse log rows, spans, HTTP 5xx spans,
logs with observed severity, spans with observed HTTP status. Absence of a typed
field is never a successful outcome. Projection must bound times separately.
"""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import combinations

import numpy as np

SOURCES = ("journal", "trace")
HEADS = ("volume", "adverse")
N_COLS = 6
BLOCK = 20
N_BLOCKS = 9
MAX_COUNT = 2**31 - 1
ALLOCATIONS = np.zeros((84, N_BLOCKS), dtype=np.int64)
for _i, _indices in enumerate(combinations(range(N_BLOCKS), 3)):
    ALLOCATIONS[_i, list(_indices)] = 1
ALLOCATIONS.flags.writeable = False
# itertools.combinations is lexicographic: final allocation is observed blocks 6,7,8.
TARGET = -1


@dataclass(frozen=True)
class Card:
    """A base quantity plus its explicit observational support (all in rows)."""
    source: str
    observed_total: int
    typed_total: int
    adverse_total: int

    def interval(self):
        if not self.observed_total:
            return (0., 1.)
        n, k, e = self.observed_total, self.typed_total, self.adverse_total
        return (e / n, (e + n - k) / n)


def _read(x, n):
    a = np.asarray(x)
    if a.shape != (n, N_COLS) or a.dtype.kind not in "iuf":
        raise ValueError("expected bounded per-second count table")
    if np.isinf(a).any():
        raise ValueError("infinite counts")
    a = a.astype(np.float64)
    for n_col, e_col, k_col in ((0, 1, 4), (2, 3, 5)):
        total, adverse, typed = a[:, n_col], a[:, e_col], a[:, k_col]
        absent = np.isnan(total) & np.isnan(typed) & np.isnan(adverse)
        total[absent] = typed[absent] = adverse[absent] = 0
        if not (np.isfinite(total).all() and np.isfinite(typed).all()):
            raise ValueError("missing total/known opportunity")
        # Legacy projector uses NaN when typed statuses are entirely unknown.
        if np.any(np.isnan(adverse) & (typed != 0)):
            raise ValueError("unknown adverse count among typed observations")
        adverse[np.isnan(adverse)] = 0
        if (np.any(adverse < 0) or np.any(adverse > typed) or np.any(typed > total)
                or np.any(total > MAX_COUNT)):
            raise ValueError("counts must satisfy 0 <= adverse <= typed <= total")
        total[absent] = typed[absent] = adverse[absent] = -1  # reserved internal absent marker
    if not np.array_equal(a, np.floor(a)):
        raise ValueError("fractional counts")
    return a.astype(np.int64)


def _strengths(blocks):
    # Pooled assignment is label-blind; all heads/sources share the same allocation.
    target = ALLOCATIONS @ blocks
    ref = blocks.sum(axis=0) - target
    out = {}
    cards = {}
    for name, n, e, k in (("journal", 0, 1, 4), ("trace", 2, 3, 5)):
        x, y = target[:, n], ref[:, n]
        if blocks[:, n].sum() == 0:
            continue  # No confirmed opportunity in either window.
        # Compare count rates on a common 20-second exposure. Two-sided as both
        # a traffic collapse and a burst are operational alternatives.
        out[name, "volume"] = np.abs(np.log1p(x / 3) - np.log1p(y / 6))
        # Event probability over ALL observed rows is only partially identified.
        # A rise is certain in this descriptive sense only when query lower bound
        # exceeds reference upper bound. No sampling/exchangeability claim.
        low = np.divide(target[:, e], x, out=np.zeros(84), where=x > 0)
        ref_upper = np.divide(ref[:, e] + y - ref[:, k], y,
                              out=np.ones(84), where=y > 0)
        # Distinct from measuring changes in field coverage: those are not faults.
        if blocks[:, k].sum():
            out[name, "adverse"] = np.maximum(0., low - ref_upper)
        cards[name] = {
            "reference": Card(name, int(y[-1]), int(ref[-1,k]), int(ref[-1,e])),
            "current": Card(name, int(x[-1]), int(target[-1,k]), int(target[-1,e])),
        }
    return out, cards


def _tail(x):
    # Right-continuous survival; ties must not be broken to manufacture evidence.
    return (len(x) - np.searchsorted(np.sort(x), x, side="left")) / len(x)


def _logrank(x):
    return -np.log(_tail(x))


def _reduce(heads, *, keep_sources=SOURCES, keep_heads=HEADS):
    """Combine within common provenance first, then pool synchronized source scores."""
    source_heads = {s: [v for (source, head), v in heads.items()
                        if source == s and head in keep_heads] for s in keep_sources}
    families = {s: _logrank(np.maximum.reduce([_logrank(v) for v in hs]))
                for s, hs in source_heads.items() if hs}
    if not families:
        return {}, {}
    x = np.stack(list(families.values()))
    sparse = _logrank(x.max(axis=0))
    dense = _logrank(x.mean(axis=0))  # proportional to Fisher sum of log-tail ranks
    joint = _logrank(np.maximum(sparse, dense))
    return {"candidate": joint, "max_family": sparse, "mean_family": dense}, families


def _flat(heads):
    # One calculation over the identical raw heads. A role organization cannot
    # outperform its exact deterministic implementation inside a single model.
    arrays = []
    for s in SOURCES:
        pp = [_tail(heads[s,h]) for h in HEADS if (s,h) in heads]
        if pp:
            arrays.append(_tail(-np.min(pp, axis=0)))
    if not arrays:
        return None
    p = np.stack(arrays)
    sparse = _tail(-p.min(axis=0))
    dense = _tail((-np.log(p)).mean(axis=0))
    return float(1 - _tail(-np.minimum(sparse, dense))[TARGET])


def _at(x):
    return float(-np.expm1(-x[TARGET]))


def score(reference, decision):
    """Frozen feature-only inference; consumes no phase, labels, IDs or absolute time."""
    ref, query = _read(reference, 120), _read(decision, 60)
    samples = np.concatenate([ref, query])
    missing = []
    for source, cols in (("journal", [0,1,4]), ("trace", [2,3,5])):
        if np.any(samples[:,cols[0]] < 0):
            # Incomparable coverage of capture clocks. Drop this source for every
            # allocation, not just the positions where a gap was observed.
            samples[:,cols] = 0
            missing.append(source)
    blocks = samples.reshape(N_BLOCKS, BLOCK, N_COLS).sum(axis=1)
    heads, cards = _strengths(blocks)
    ensemble, families = _reduce(heads)
    scores = {k: _at(ensemble[k]) if k in ensemble else None
              for k in ("candidate", "max_family", "mean_family")}
    scores["matched_single"] = _flat(heads)
    present = [1 - _tail(v)[TARGET] for v in heads.values()]
    scores["simple_mean"] = float(np.mean(present)) if present else None
    scores["simple_max"] = float(max(present)) if present else None
    for s in SOURCES:
        scores["family:"+s] = _at(families[s]) if s in families else None
        other, _ = _reduce(heads, keep_sources=[v for v in SOURCES if v != s])
        scores["without_family:"+s] = _at(other["candidate"]) if other else None
    for h in HEADS:
        single, _ = _reduce(heads, keep_heads=[h])
        other, _ = _reduce(heads, keep_heads=[v for v in HEADS if v != h])
        scores["role:"+h] = _at(single["candidate"]) if single else None
        scores["without_role:"+h] = _at(other["candidate"]) if other else None
    for s in SOURCES:
        for h in HEADS:
            v = heads.get((s,h))
            scores[s+":"+h] = float(1 - _tail(v)[TARGET]) if v is not None else None
    return {"scores": scores, "unavailable_capture": missing, "support": {s: {
        window: {"n": row.observed_total, "typed": row.typed_total,
                 "adverse": row.adverse_total, "rate_bounds": row.interval()}
        for window, row in capture.items()} for s, capture in cards.items()},
        "effect_authorized": False}


def native(decision):
    """Run both read-only native profiles on the same admitted rows.

    Diagnostics, NOT information-matched algorithm comparisons: the native input
    contract does not accept the entire baseline or partially identified rates.
    No simple assumption translates unknown HTTP outcomes into success.
    """
    from backend.security_ingest import SecurityEventV2
    from scripts.genesis4_collective import native_comparisons

    rows = _read(decision, 60)
    for cols in ([0,1,4], [2,3,5]):
        if np.any(rows[:,cols[0]] < 0):
            rows[:,cols] = 0
    view = rows.reshape(3, 20, N_COLS).sum(axis=1)
    start = datetime(2025, 1, 1, tzinfo=UTC)
    events = []
    for i, (logs, errors, spans, failed, _known_log, known_http) in enumerate(view):
        at = start + timedelta(seconds=20*(i+1))
        common = dict(tenant="research", asset="service", version=2, observed=at)
        if errors:
            events.append(SecurityEventV2(**common, source="journal", event_id=f"l{i}", kind="log",
                action="error", outcome="failure"))
        if spans and (failed or known_http == spans):
            # No latency or cross-source independence is invented. The rate only
            # describes all observed spans if every span has a known status.
            rate = float(failed / spans) if known_http == spans else None
            extras = {"error_rate": rate} if rate is not None else {}
            events.append(SecurityEventV2(**common, source="trace", event_id=f"t{i}", kind="metric",
                action="degradation",
                outcome="failure" if failed else "unknown", **extras))
    out = native_comparisons(events, start+timedelta(seconds=60), tenant="research")
    result = {}
    for key in ("core12", "extended19"):
        if out[key]["effect_authorized"] is not False:
            raise ValueError("unexpected effect authority")
        result[key] = out[key]["operational_referral"] if events else None
    return result
