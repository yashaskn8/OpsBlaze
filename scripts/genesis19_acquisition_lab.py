"""Controlled signed impulse-response lab. Reads are simulated existing measurements.

This is not evidence of access to such controlled contrasts in real infrastructure.
No output authorizes creating an intervention. All candidate mechanisms and exact
read signatures are supplied in advance; there is no claim the family is exhaustive
outside the simulator. No estimated statistical intervals are treated as hard support.
"""

from collections import Counter, defaultdict
from itertools import product
import json
from math import log2
from statistics import median
import time

from scripts.genesis19_acquisition import Probe, plan

M = tuple((d, s, a, m) for d, s, m in product((0, 1), (0, 1), ("none", "physical", "filter"))
          for a in ((-1, 1) if s else (0,)))
LABELS = tuple(f"{d}:{s}:{m}" for d, s, _, m in M)
KINDS = ("passive_export", "archived_isolated_input", "archived_host_contrast",
         "calibration_export", "calibration_raw", "downstream_trace", "clock_control")


def signature(world, kind):
    d, s, sign, memory = world
    # Causal equations in a noiseless impulse rig. X has a known independent drive
    # U and a parent H. The signed H coefficient allows reinforcement/cancellation.
    h = int(kind in ("passive_export", "archived_host_contrast", "downstream_trace"))
    u = 1 if kind == "archived_isolated_input" else -h if kind == "archived_host_contrast" else 0
    x = h + u
    # The calibration read has a known instrumented unit impulse at Y.
    drive = d * x + sign * s * h + int(kind.startswith("calibration_"))
    raw = [drive]
    exported = [drive]
    for _ in range(2):
        raw.append(raw[-1] / 2 if memory == "physical" else 0)
        exported.append(raw[-1] + (exported[-1] / 2 if memory == "filter" else 0))
    if kind == "clock_control":
        return "synchronized"
    if kind == "downstream_trace":  # lagged child sees pre-export state
        return f"{raw[1]:g}"
    if kind == "calibration_raw":
        return f"{raw[1]:g}"
    if kind == "calibration_export":
        return f"{exported[1]:g}"
    return f"{exported[0]:g}"


def make(menu, tariff):
    return tuple(Probe(k, t, tuple(frozenset((signature(w, k),)) for w in M))
                 for k, t in zip(menu, tariff, strict=True))


def run():
    scenes = {
        "model_with_archived_contrasts": (KINDS, (1, 2, 3, 2, 2, 1, 1)),
        "equal_cost": (KINDS, (1,) * 7),
        "natural_export_only": (("passive_export", "clock_control"), (1, 1)),
        "no_raw_reference": (tuple(k for k in KINDS if k not in ("calibration_raw", "downstream_trace")),
                              (1, 2, 3, 2, 1)),
        "raw_read_unavailable": (KINDS, (1, 2, 3, 2, 2, 1, 1)),
    }
    out = {}
    for condition, (menu, tariffs) in scenes.items():
        probes = make(menu, tariffs)
        for reads, budget in ((2, 4), (3, 5), (4, 7), (7, 32)):
            for method in ("exact", "one_step", "cheapest", "information_per_cost"):
                scores = Counter()
                families = defaultdict(Counter)
                elapsed = []
                for n, world in enumerate(M):
                    h = ()
                    start = time.perf_counter_ns()
                    while True:
                        look = min(reads, len(h) + 1)
                        q = plan(LABELS, probes, reads=reads if method == "exact" else look,
                                 budget=budget, history=h)
                        if q.status == "CONDITIONAL" or len(h) == reads:
                            break
                        affordable = [p for p in probes if p.cost <= budget - q.spent and
                                      p.key not in dict(h)]
                        if not affordable:
                            break
                        if method in ("exact", "one_step"):
                            key = q.next_probe
                        elif method == "cheapest":
                            key = min(affordable, key=lambda p: (p.cost, p.key)).key
                        else:
                            def rank(p, survivors=q.survivors):
                                counts = Counter(next(iter(p.supports[i])) for i in survivors)
                                norm = len(survivors)
                                entropy = sum(-v / norm * log2(v / norm) for v in counts.values())
                                return -entropy / p.cost, p.cost, p.key
                            key = min(affordable, key=rank).key
                        if key is None:
                            break
                        outcome = (None if condition == "raw_read_unavailable" and key == "calibration_raw"
                                   else signature(world, key))
                        h += ((key, outcome),)
                    elapsed.append((time.perf_counter_ns() - start) / 1e6)
                    c = dict(n=1, correct=int(q.label == LABELS[n]),
                             wrong=int(q.label is not None and q.label != LABELS[n]),
                             abstained=int(q.label is None), reads=q.reads_used, cost=q.spent)
                    scores.update(c)
                    families[f"direct={world[0]} shared={world[1]} {world[3]}"].update(c)
                out[f"{condition}/reads={reads}/budget={budget}/{method}"] = dict(
                    overall=scores, by_mechanism=families, median_ms=median(elapsed))
    return out


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, sort_keys=True))
