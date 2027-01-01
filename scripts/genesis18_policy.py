"""Bounded hypothetical probe planning. No dispatch, mutations or tenant state."""

from __future__ import annotations

import itertools
from collections import defaultdict
from functools import lru_cache
from math import prod

from backend.investigator import causal_engine as ce
from backend.investigator.adaptive_robust import _certify_root_causes

KINDS = (
    "application_logs",
    "deployment_config_change",
    "postgresql_observation",
    "resource_queue_metrics",
)
H = "service_health"
D = "service_dependencies"


def worlds(hints, parents, kinds, *, independent=False):
    """Marginalise shared mechanisms, graph uncertainty and incident-level hint quality.

    One exclusive local mechanism per service in this bounded model. A dependent
    service can be a propagated symptom. Missing and unreliable instruments have
    no recoverable witness in affected worlds. None is not a negative measurement.
    """
    n = len(kinds)
    scenarios = defaultdict(float)
    support = tuple(range(n))
    for reliable, prior in ((0.9, 0.7), (0.25, 0.3)):
        if independent:
            reliable = 0.7
        for intact, graph_mass in ((True, 0.8), (False, 0.2)):
            options = []
            for suggested, parent in zip(hints, parents, strict=True):
                local = {}
                for i, k in enumerate(kinds):
                    if not suggested or len(suggested) == n:
                        local[i] = 1 / n
                    else:
                        local[i] = (
                            reliable / len(suggested)
                            if k in suggested
                            else (1 - reliable) / (n - len(suggested))
                        )
                symptomatic = 0.75 if parent and intact and not suggested else 0.0
                local = {k: p * (1 - symptomatic) for k, p in local.items()}
                if symptomatic:
                    local[None] = symptomatic
                options.append(local)
            for row in itertools.product(*options):
                mass = (
                    prior
                    * graph_mass
                    * prod(m[k] for m, k in zip(options, row, strict=True))
                )
                if len(row) > 1 and not independent:
                    # A common mechanism for all targets has a discrete prior,
                    # with the same report likelihood as independent mechanisms.
                    if len(set(row)) == 1:
                        mass *= 1 + 0.2 * n ** (len(row) - 1)
                scenarios[row] += mass
    # An instrument outage hides its witnesses together, never as independent misses.
    if not independent:
        for row, mass in list(scenarios.items()):
            for k in support:
                if k in row:
                    hidden = tuple(None if a == k else a for a in row)
                    scenarios[hidden] += mass * 0.1 / n
    total = sum(scenarios.values())
    return {row: mass / total for row, mass in scenarios.items()}


def contingent(prior, costs, calls, budget):
    """Bellman recursion over posterior support after a whole-service observation.

    Maximize recoverable-set completion. Ties favor more individual discoveries
    and lower expected remaining cost. Exact only for these finite hypotheses.
    """

    @lru_cache(None)
    def solve(distribution, available, left, units):
        done = sum(p for row, p in distribution if not any(k is not None for k in row))
        best = (done, 0.0, 0.0, -1)
        if not left or not available:
            return best
        for k in available:
            if costs[k] > units:
                continue
            groups = defaultdict(lambda: defaultdict(float))
            for row, p in distribution:
                mask = tuple(i for i, value in enumerate(row) if value == k)
                reduced = tuple(None if val == k else val for val in row)
                groups[mask][reduced] += p
            reward = hits = 0.0
            price = 0.0
            for mask, branch in groups.items():
                mass = sum(branch.values())
                value, other, negative, _ = solve(
                    tuple(branch.items()),
                    tuple(j for j in available if j != k),
                    left - 1,
                    units - costs[k],
                )
                reward += value
                hits += mass * len(mask) + other
                price += mass * costs[k] - negative
            if (round(reward, 10), round(hits, 10), round(-price, 10)) > tuple(
                round(x, 10) for x in best[:3]
            ):
                best = (reward, hits, -price, k)
        return best

    return solve(tuple(prior.items()), tuple(range(len(costs))), calls, budget)


def investigate(menu, prices, limit, budget, now, method="joint"):
    tariffs = ce.validate_probe_budget_and_costs(
        max_probes=limit, max_cost_units=budget, probe_costs=prices
    )
    access = set(menu)
    kinds = tuple(k for k in KINDS if k in access)
    used = []
    records = []
    spent = 0

    def read(k):
        nonlocal spent
        if (
            k in used
            or k not in access
            or len(used) >= limit
            or spent + tariffs[k] > budget
        ):
            raise ValueError("inadmissible observation")
        used.append(k)
        spent += tariffs[k]
        records.extend(menu[k])
        return ce.analyze_operational_evidence(
            records, now=now, detect_latent_confounders=True
        )

    def finish(report, bound=None):
        roots, _, status = _certify_root_causes(report, records, now)
        return {
            "report": report,
            "certifiable_root_causes": roots,
            "certification_status": status,
            "probed_kinds": used,
            "probe_cost_units": spent,
            "model_completion": bound,
        }

    if H not in menu or tariffs[H] > budget or limit == 0:
        return finish(
            ce.analyze_operational_evidence([], now=now, detect_latent_confounders=True)
        )
    report = read(H)
    if (
        report.decision == "NO_FAULT_CONFIRMED"
        and not report.evidence_summary["unavailable"]
    ):
        return finish(report, 1.0)
    if D in access:
        if limit < 2 or spent + tariffs[D] > budget:
            return finish(report)
        report = read(D)
    if method == "fixed":
        for k in sorted(kinds, key=lambda t: (tariffs[t], t)):
            if spent + tariffs[k] <= budget and len(used) < limit:
                report = read(k)
        return finish(report)
    if ce._should_stop_adaptive(report, records, now, access, set(used)) or not kinds:
        return finish(report)
    _, targets = ce._degraded_service_uncertainty(records, now, access, set(used))
    children = {a for a, b in report.dependency_edges if b in targets}
    hints = defaultdict(set)
    for r in records:
        if r.source_kind == H:
            hints[r.target_service].update(set(kinds) & ce.health_witnesses([r], now))
    # Exclude generic upstream symptoms when a degraded dependency can account
    # for them, never a service with an independent mechanism clue.
    focus = tuple(s for s in targets if s not in children or hints[s]) or tuple(targets)
    if not focus:
        return finish(report)
    if len(focus) > 4:
        # A separate scalable selection is needed. Avoid reopening paid reads.
        while len(used) < limit:
            _, remaining = ce._degraded_service_uncertainty(
                records, now, access, set(used)
            )
            choices = [
                k for k in kinds if k not in used and tariffs[k] + spent <= budget
            ]
            if not remaining or not choices:
                break
            best = max(
                choices,
                key=lambda k: (
                    (1 + sum(k in hints[s] for s in remaining)) / tariffs[k],
                    k,
                ),
            )
            report = read(best)
        return finish(report)
    prior = worlds(
        [hints[s] for s in focus],
        [s in children for s in focus],
        kinds,
        independent=method == "factorized",
    )
    pending = list(range(len(kinds)))
    upper = None
    while pending and len(used) < limit:
        reduced = {
            tuple(pending.index(k) if k in pending else None for k in row): p
            for row, p in prior.items()
        }
        value, _, _, j = contingent(
            reduced,
            [tariffs[kinds[i]] for i in pending],
            limit - len(used),
            budget - spent,
        )
        if upper is None:
            upper = value
        if j < 0:
            break
        i = pending.pop(j)
        k = kinds[i]
        report = read(k)
        if ce._should_stop_adaptive(report, records, now, access, set(used)):
            break
        roots, _, _ = _certify_root_causes(report, records, now)
        direct = {r["service"] for r in roots}
        unavailable = {
            r.target_service
            for r in records
            if r.source_kind == k and r.availability != "OBSERVED"
        }
        update = defaultdict(float)
        for row, p in prior.items():
            mass = p
            for idx, s in enumerate(focus):
                if s in unavailable:
                    continue
                if row[idx] == i:
                    mass *= 0.94 if s in direct else 0.06
                elif s in direct and row[idx] is not None:
                    mass *= 0.01
            # Collapse paid sensors without treating an unavailable result as a negative.
            left = tuple(
                None if a == i or focus[t] in direct else a for t, a in enumerate(row)
            )
            update[left] += mass
        total = sum(update.values())
        prior = {row: p / total for row, p in update.items()}
    return finish(report, upper)
