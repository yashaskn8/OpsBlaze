"""Offer one eligible, same-scope path from a supplied menu of physically available reads."""
from .genesis19_route_acquisition import choose_path


def design_path(routes, lower, upper, permitted, **options):
    """Rank one-read conditional uncertainty; never synthesize or execute a path.

    The caller owns physical feasibility, consistent calibration, authorization,
    provenance, and cost accounting. No truth, latent parameters or future read
    enters the design. A score is a design heuristic, not a causal conclusion.
    """
    if type(permitted) is not tuple or len(permitted) > 64:
        raise ValueError("expected a bounded supplied physical menu")
    if len({p.key for p in permitted}) != len(permitted):
        raise ValueError("duplicate candidate")
    ranked = []
    for p in permitted:
        item = choose_path(routes, lower, upper, (p,), reads=1, budget=p.cost, **options)
        if item.status != "model_conditional" or len(item.feasible) <= 1:
            return None
        # Conditional branch sizes, with no assumption about prevalence.
        labels_by_bin = {}
        for bins in item.probes[0].supports:
            for b in bins:
                labels_by_bin[b] = labels_by_bin.get(b, 0) + 1
        counts = tuple(labels_by_bin.values())
        if not counts or min(counts) == len(item.feasible):
            continue
        ranked.append(((max(counts), sum(counts)/len(counts), p.cost, p.key), p))
    return min(ranked,key=lambda x:x[0])[1] if ranked else None
