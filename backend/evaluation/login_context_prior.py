"""Retrospective, non-authorizing coarse context for sparse login histories.

Scores are workload ranks, not probabilities that the person or device is
compromised. Only prior buckets' observed success/failure metadata contributes.
No IP, identity, geography lookup, threat list, or ATO label is retained.
"""

from __future__ import annotations

from collections import Counter, OrderedDict
from collections.abc import Iterable
from math import exp2, log

from backend.evaluation.causal_login_risk import LoginObservation

Context = tuple[str, ...]
Cell = tuple[int, float, float]


def _keys(row: LoginObservation) -> tuple[Context, ...]:
    c, a, b, d = row.country, row.asn, row.browser, row.device
    # Coarse grouped contexts; correlated fields do not count as independent evidence.
    return tuple(
        (name, *values)
        for name, *values in (
            ("country", c),
            ("network", a),
            ("client", b),
            ("device", d),
            ("network-client", a, b),
            ("country-device", c, d),
        )
        if all(v is not None for v in values)
    )


def _previous(cell: Cell | None, now: int) -> tuple[float, float]:
    if cell is None:
        return 0.0, 0.0
    last, n, f = cell
    decay = exp2(-min((now - last) / 10080, 80.0))
    return n * decay, f * decay


class LoginContextPrior:
    """One instance per estate. Never pool data across tenants; reset at boundaries.

    Retain at most 32K observed categories, decaying by a seven-day half-life.
    32 prior-equivalent observations shrink each contextual failure frequency
    toward the global observed failure frequency. Only supported success records
    receive a review rank, after the first 1,000 historical attempts and eight
    previous observations of at least one coarse context. Same-minute observations
    never influence one another; contradictory/malformed inputs fail atomically.
    """

    def __init__(self, *, max_cells: int = 32768):
        if type(max_cells) is not int or not 32 <= max_cells <= 131072:
            raise ValueError("invalid bounded context capacity")
        self.max_cells = max_cells
        self.cells: OrderedDict[Context, Cell] = OrderedDict()
        self.global_cell: Cell | None = None
        self.last_minute: int | None = None
        self.evictions = 0

    def observe_minute(
        self, minute: int, rows: Iterable[LoginObservation]
    ) -> list[float | None]:
        if (
            type(minute) is not int
            or not 0 <= minute <= 2**31
            or (self.last_minute is not None and minute <= self.last_minute)
        ):
            raise ValueError("expected increasing integer epoch minutes")
        batch = []
        for row in rows:
            if not isinstance(row, LoginObservation) or len(batch) >= 20000:
                raise ValueError("invalid or oversized minute")
            batch.append(row)
        if not batch:
            raise ValueError("empty context bucket")
        n, f = _previous(self.global_cell, minute)
        base = (f + 1) / (n + 2)
        prior_log_odds = log(base / (1 - base))
        # Minute-local caches only; no identity or cross-minute score retention.
        # Shared clients and country/network pairs recur across many independent
        # logins. Each supported key has one identical prior throughout this minute.
        key_cache = {}
        key_lift = {}
        score_cache = {}
        increments = Counter()
        bad = Counter()
        answers = []
        for row in batch:
            context = (row.country, row.asn, row.browser, row.device)
            keys = key_cache.get(context)
            if keys is None:
                keys = key_cache[context] = _keys(row)
            if not row.success or n < 1000:
                answers.append(None)
            else:
                if keys not in score_cache:
                    signals = []
                    for key in keys:
                        if key not in key_lift:
                            m, k = _previous(self.cells.get(key), minute)
                            if m < 8:
                                key_lift[key] = None
                            else:
                                p = (k + 32 * base) / (m + 32)
                                lift = max(-4.0, min(4.0, log(p / (1 - p)) - prior_log_odds))
                                key_lift[key] = max(0.0, lift) * m / (m + 32)
                        if key_lift[key] is not None:
                            signals.append(key_lift[key])
                    # Never add marginal and joint observations as independent votes.
                    score_cache[keys] = max(signals) if signals else None
                answers.append(score_cache[keys])
            increments.update(keys)
            if not row.success:
                bad.update(keys)
        # Refresh touched resident histories before admitting any new key. A
        # lexically earlier newcomer must not evict a resident whose frozen
        # pre-minute support is still needed below. Under genuine oversubscription
        # LRU expires untouched keys first, then refreshed keys if necessary;
        # lexical order is the deterministic tie-break within each cohort.
        ordered_keys = sorted(increments, key=lambda key: (key not in self.cells, key))
        for key in ordered_keys:
            count = increments[key]
            m, k = _previous(self.cells.get(key), minute)
            if key not in self.cells and len(self.cells) >= self.max_cells:
                self.cells.popitem(last=False)
                self.evictions += 1
            self.cells[key] = (minute, m + count, k + bad[key])
            self.cells.move_to_end(key)
        self.global_cell = (
            minute,
            n + len(batch),
            f + sum(not r.success for r in batch),
        )
        self.last_minute = minute
        return answers
