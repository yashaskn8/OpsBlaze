"""Prospective same-center evidence menu experiment, not data acquisition."""

import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from scripts.genesis21_moment_bounds import identify as componentwise
from scripts.genesis21_moment_eval import controls, scalar_bound
from scripts.genesis21_moment_scope import CalibratedMomentDeclaration
from scripts.genesis22_evidence_plan import ProspectivePackage, plan, utility
from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis22_orthant_eval import score


def menu(E, e):
    current_g = E * 2.5
    current_h = e * 2.5
    shared = current_g.copy()
    shared[1:, 1:] = E[1:, 1:]
    direct = current_h.copy()
    direct[0] = e[0]
    nuisance = current_h.copy()
    nuisance[1:] = e[1:]
    cross = current_g.copy()
    cross[0, :] = E[0, :]
    cross[:, 0] = E[:, 0]
    options = [
        ProspectivePackage(
            "shared_gram", "synthetic bounded calibration fixture", 1, shared, current_h
        ),
        ProspectivePackage(
            "direct_rhs", "synthetic bounded calibration fixture", 1, current_g, direct
        ),
        ProspectivePackage(
            "nuisance_rhs",
            "synthetic bounded calibration fixture",
            1,
            current_g,
            nuisance,
        ),
        ProspectivePackage(
            "cross_gram", "synthetic bounded calibration fixture", 1, cross, current_h
        ),
        ProspectivePackage(
            "all_moments", "synthetic two-unit calibration fixture", 2, E, e
        ),
    ]
    return current_g, current_h, options


def select(method, S, r, E, e, packages):
    def interval(G, h):
        if method == "uniform":
            return scalar_bound(S, r, G, h)
        return componentwise(S, r, G, h, margin=0.1).intervals

    current = utility(interval(E, e), (0,), 0.1)
    candidates = [
        (utility(interval(p.gram_error, p.rhs_error), (0,), 0.1), p.identity)
        for p in packages
        if p.cost == 1
    ]
    result = min(candidates)
    return result[1] if result[0] < current else None


def evaluate(count=8):
    records = defaultdict(list)
    for name, S, r, E, e, truth in controls(count=count):
        g, h, packages = menu(E, e)
        design = CalibratedMomentDeclaration(
            tuple(f"coef_{j}" for j in range(len(S))),
            "synthetic declared error envelope",
            "synthetic population center",
            True,
            True,
            True,
            True,
        )
        decision = plan(
            S,
            r,
            g,
            h,
            declaration=design,
            packages=packages,
            targets=(0,),
            budget=1,
            margin=0.1,
        )
        available = [p for p in packages if p.cost == 1]
        budget_mass = max(
            available,
            key=lambda p: float(np.sum(g - p.gram_error) + np.sum(h - p.rhs_error)),
        )
        chosen = {
            "uniform_plan": select("uniform", S, r, g, h, packages),
            "componentwise_plan": select("componentwise", S, r, g, h, packages),
            "mass_plan": budget_mass.identity,
            "orthant_plan": decision.selected,
        }
        row = {}
        for method, identity in chosen.items():
            p = next((p for p in available if p.identity == identity), None)
            G, H = (p.gram_error, p.rhs_error) if p else (g, h)
            bounds = orthants(S, r, G, H, margin=0.1).intervals
            lo, hi = bounds[0]
            row[method] = {
                "choice": identity,
                "width": hi - lo if lo is not None and hi is not None else None,
                "score": score((bounds[0],), truth[:1]),
            }
        records[name].append(row)
    totals = {
        m: {
            k: sum(r[m]["score"][k] for rr in records.values() for r in rr)
            for k in ("correct", "wrong", "bounded", "undetermined", "excluded")
        }
        for m in ("uniform_plan", "componentwise_plan", "mass_plan", "orthant_plan")
    }
    return {
        "cases": sum(map(len, records.values())),
        "cost_per_package": 1,
        "scope": "oracle mock calibration envelopes and same fixed center, no purchased/observed evidence",
        "summary": totals,
        "rows": records,
    }


if __name__ == "__main__":
    Path("docs/engineering/genesis_xxii/evidence_plan_dev.json").write_text(
        json.dumps(evaluate(), indent=2) + "\n"
    )
