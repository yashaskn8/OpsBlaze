"""Non-authorizing, causal aggregation of defensive identity observations."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.security_ingest import AnySecurityEvent


def unique_observations(
    events: Iterable[AnySecurityEvent], *, tenant: str | None = None
) -> Iterator[AnySecurityEvent]:
    """Collapse identical deliveries, reject conflicting or mixed-tenant evidence.

    Check the entire observation before discarding unrelated/missing facts: the
    same reference cannot appear as both a failed and successful login.
    """
    seen = {}
    for index, event in enumerate(events):
        if index >= 50_000:
            raise ValueError("identity correlation input exceeds 50,000 observations")
        if tenant is None:
            tenant = event.tenant
        if event.tenant != tenant:
            raise PermissionError("cross-tenant identity evidence rejected")
        key = f"{event.source}:{event.event_id}"
        if key in seen:
            prior = seen[key]
            if (prior.source, prior.event_id) != (event.source, event.event_id):
                raise ValueError("ambiguous serialized event evidence reference")
            if prior != event:
                raise ValueError("conflicting observations for one identity evidence reference")
            continue
        seen[key] = event
        yield event


def credential_pattern_times(
    events: Iterable[AnySecurityEvent],
) -> dict[tuple[str, str], datetime]:
    """Correlate *observable* facts; absence of a principal prevents attribution.

    Three distinct failed authentications within five minutes preceding (or
    coincident with) a successful privilege change on the same tenant/asset/
    principal form an investigative lead, not a compromise decision. Duplicates,
    unrelated subjects, protective revocation, and failed changes do not qualify.
    """
    groups = defaultdict(list)
    max_window = timedelta(minutes=5)
    for event in unique_observations(events):
        principal = getattr(event, "principal_hash", None)
        if not principal:
            continue
        failure = (
            event.kind == "identity"
            and event.action in {"login", "mfa_challenge"}
            and event.outcome == "failure"
        )
        change = event.outcome == "success" and (
            (event.kind == "identity" and event.action == "privilege")
            or (event.kind == "cloud" and event.action == "iam_change")
            or (event.kind == "kubernetes" and event.action == "rbac_change")
        )
        if not (failure or change):
            continue
        groups[event.tenant, event.asset, principal].append(
            (event.observed, int(change))
        )
    matched = {}
    for (_, asset, principal), rows in groups.items():
        failures = deque()
        for when, change in sorted(rows):
            while failures and when - failures[0] > max_window:
                failures.popleft()
            if not change:
                failures.append(when)
            elif len(failures) >= 3:
                matched[asset, principal] = when
                break
    return matched


def credential_pattern_assets(events: Iterable[AnySecurityEvent]) -> set[str]:
    return {asset for asset, _ in credential_pattern_times(events)}
