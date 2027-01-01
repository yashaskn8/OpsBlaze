"""Research-only costed witness planning on XVIII's original four-modality contract.

Uses existing record admission and root certification unchanged. Health and topology
are charged first under the same protocol. A likely propagated symptom remains a
possible local fault; unread records cannot inform a choice. Not an actuator.
"""

from itertools import combinations
from math import prod

from backend.investigator import causal_engine as ce
from backend.investigator.adaptive_robust import _certify_root_causes
from scripts.genesis18_policy import D, H, KINDS


def investigate(menu, prices, limit, budget, now):
    tariffs = ce.validate_probe_budget_and_costs(
        max_probes=limit, max_cost_units=budget, probe_costs=prices
    )
    keys = set(menu)
    kinds = tuple(k for k in KINDS if k in keys)
    used, records = [], []
    spent = 0
    report = ce.analyze_operational_evidence([], now=now, detect_latent_confounders=True)

    def read(k):
        nonlocal spent, report
        if k not in keys or k in used or len(used) >= limit or tariffs[k] > budget - spent:
            raise ValueError("inadmissible read")
        spent += tariffs[k]
        used.append(k)
        records.extend(menu[k])
        report = ce.analyze_operational_evidence(records, now=now, detect_latent_confounders=True)

    def status():
        roots, _, certification = _certify_root_causes(report, records, now)
        return dict(report=report, certifiable_root_causes=roots, certification_status=certification,
                    probed_kinds=used, probe_cost_units=spent)

    if H not in keys or not limit or tariffs[H] > budget:
        return status()
    read(H)
    if report.decision == "NO_FAULT_CONFIRMED" and not report.evidence_summary["unavailable"]:
        return status()
    if D in keys:
        if len(used) == limit or tariffs[D] > budget - spent:
            return status()
        read(D)
    while len(used) < limit and not ce._should_stop_adaptive(report, records, now, keys, set(used)):
        _, targets = ce._degraded_service_uncertainty(records, now, keys, set(used))
        pending = tuple(k for k in kinds if k not in used and tariffs[k] <= budget - spent)
        if not targets or not pending:
            break
        downstream = {s for s, dep in report.dependency_edges if dep in targets}
        probs = []
        for s in targets:
            hints = set(kinds) & ce.health_witnesses([r for r in records if r.target_service == s], now)
            # Reuse the original mixture's 0.9*0.7 + 0.25*0.3 expected hint reliability,
            # and 0.75*0.8 probability of pure propagation in an unexplained caller.
            signal = 0.705
            local = 0.4 if s in downstream and not hints else 1.0
            probs.append((
                1.0 - local,
                {k: local * (
                    1.0 / len(kinds) if not hints or len(hints) == len(kinds) else
                    signal / len(hints) if k in hints else
                    (1.0 - signal) / (len(kinds) - len(hints))
                ) for k in kinds},
            ))
        # Unconfirmed spent sensors are intentionally not treated as impossible
        # mechanisms; a missing per-service result is not a negative measurement.
        options = (
            subset for size in range(1, min(len(pending), limit - len(used)) + 1)
            for subset in combinations(pending, size)
            if sum(tariffs[k] for k in subset) <= budget - spent
        )

        def rank(subset, probs=probs):
            local = [sum(q[k] for k in subset) for _, q in probs]
            return (prod(skip + val for (skip, _), val in zip(probs, local, strict=True)),
                    sum(local), -sum(tariffs[k] for k in subset))

        selected = max(options, key=rank, default=())
        if not selected:
            break
        read(min(selected, key=lambda k, beliefs=probs: (tariffs[k], -sum(q[k] for _, q in beliefs), k)))
    return status()
