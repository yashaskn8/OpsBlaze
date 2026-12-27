"""Bounded retrospective login-risk comparator. Returns ranks, never proof of compromise.

Histories use only prior observations. IDs are opaque keys; no lookup, remote call,
mutation, block or recommended automatic response is possible. Missing context is
not an unfamiliar feature.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from math import exp, isfinite, log1p


@dataclass(frozen=True, slots=True)
class LoginObservation:
    user: str
    country: str | None
    asn: str | None
    browser: str | None
    device: str | None
    success: bool

    def __post_init__(self):
        if (
            not isinstance(self.user, str)
            or not 0 < len(self.user) <= 96
            or not self.user.strip()
            or type(self.success) is not bool
        ):
            raise ValueError("bounded pseudonym and explicit boolean outcome required")
        for value in (self.country, self.asn, self.browser, self.device):
            if value is not None and (
                not isinstance(value, str)
                or not 0 < len(value) <= 128
                or not value.strip()
            ):
                raise ValueError("invalid optional login context")


@dataclass(slots=True)
class _History:
    successes: int = 0
    contexts: deque = field(default_factory=lambda: deque(maxlen=8))
    failed: deque = field(default_factory=lambda: deque(maxlen=8))


class LoginRiskReplay:
    """Compare a fixed single-context novelty score with contextual corroboration.

    Country-only comparator uses previous successful contexts; candidate also
    considers network, browser and device novelty plus recent prior failed attempts.
    Both abstain on an event without two previous successful logons. Numeric scores
    are ranking statistics, not probabilities or calibrated severity.
    """

    def __init__(self, *, max_users: int = 100000):
        if type(max_users) is not int or not 1 <= max_users <= 250000:
            raise ValueError("invalid user history capacity")
        self.max_users = max_users
        self.users = OrderedDict()
        self.last_time = None
        self.evictions = 0

    def observe_batch(
        self, timestamp: float, rows: Iterable[LoginObservation]
    ) -> list[tuple[float, float] | None]:
        if (
            type(timestamp) not in (int, float)
            or abs(timestamp) > 1e12
            or not isfinite(timestamp)
            or (self.last_time is not None and timestamp <= self.last_time)
        ):
            raise ValueError("finite strictly increasing batch time required")
        batch = []
        for row in rows:
            if len(batch) >= 20000 or not isinstance(row, LoginObservation):
                raise ValueError("invalid or oversized login batch")
            batch.append(row)
        if not batch:
            raise ValueError("empty login batch")
        answers = []
        for row in batch:
            h = self.users.get(row.user)
            if h is None or h.successes < 2 or not row.success:
                answers.append(None)
                continue
            values = (row.country, row.asn, row.browser, row.device)
            novelty = []
            for j, value in enumerate(values):
                prior = [x[j] for x in h.contexts if x[j] is not None]
                novelty.append(
                    0.0
                    if value is None or not prior
                    else 1 - sum(z == value for z in prior) / len(prior)
                )
            geo, network, client, device = novelty
            recent = sum(
                exp(-(timestamp - t) / 300) for t in h.failed if timestamp - t <= 1800
            )
            corroboration = min(geo, client) + min(network, device)
            rank = 2 * geo + network + client + device + corroboration + log1p(recent)
            answers.append((geo, rank))
        # Every same-time row was scored before any same-time row was ingested.
        for row in sorted(
            batch,
            key=lambda r: (
                r.user,
                r.country or "",
                r.asn or "",
                r.browser or "",
                r.device or "",
                r.success,
            ),
        ):
            h = self.users.get(row.user)
            if h is None:
                if len(self.users) >= self.max_users:
                    self.users.popitem(last=False)
                    self.evictions += 1
                h = self.users[row.user] = _History()
            else:
                self.users.move_to_end(row.user)
            if row.success:
                h.successes = min(1_000_000, h.successes + 1)
                h.contexts.append((row.country, row.asn, row.browser, row.device))
            else:
                h.failed.append(timestamp)
        self.last_time = timestamp
        return answers
