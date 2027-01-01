"""Counter-hypothesis to single-site suppression, for offline differential diagnosis."""

import math
from collections import defaultdict

from backend.investigator.execution_path import PathWindow
from scripts.omega3_nezha import _contrast


def rank_switch(before: PathWindow, after: PathWindow):
    """Require a lost AND a newly frequent site on the same matched route."""
    traces = {t for group in before.calls.values() for t in group}
    if any(not traces.isdisjoint(group) for group in after.calls.values()):
        raise ValueError("reference and incident traces overlap")
    loss, gain = defaultdict(float), defaultdict(float)
    terms = before.hits.keys() | after.hits.keys()
    for key in terms:
        route, _ = key
        n, m = len(before.calls.get(route, ())), len(after.calls.get(route, ()))
        a, b = len(before.hits.get(key, ())), len(after.hits.get(key, ()))
        loss[route] = max(loss[route], _contrast(a, b, n, m))
        gain[route] = max(gain[route], _contrast(b, a, m, n))
    floor = math.sqrt(2 * math.log(max(1, len(terms)) / 0.01))
    scores = defaultdict(float)
    for route in loss:
        # Intersection of two directional contrasts. Correlated sites do
        # not multiply support. A disappearing channel alone cannot pass.
        score = min(loss[route], gain[route])
        if score >= floor:
            scores[route[0]] = max(scores[route[0]], score)
    ranked = sorted(scores.items(), key=lambda p: (-p[1], p[0]))
    return [] if len(ranked) > 1 and ranked[0][1] == ranked[1][1] else ranked
