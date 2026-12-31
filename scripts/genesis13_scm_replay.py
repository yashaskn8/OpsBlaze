"""Replay exposed XII.2 cases with the original generator and matched solver inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import Counter
from pathlib import Path

import numpy as np

from backend.investigator.scm_solver import (
    _latent_pair_bayes_factor,
    fit_scm_models,
    localize_scm,
    score_scm_block,
)
from scripts.genesis11_eval_suite import _sim_xi

ROOT = Path("docs/engineering")
FAMILIES = {
    "mech": (
        "linear_dag",
        "lagged_linear",
        "nonlinear_tanh",
        "heavy_tail_ar",
        "latent_confounded",
        "dense_diamond",
    ),
    "stress": (
        "extreme_10sd",
        "triple_root",
        "weight_drift",
        "heavy_tail_t3_ar",
        "contam_mixture",
    ),
    "disjoint_scm": ("laplace_noise", "unseen_atan_ar", "hetero_merge", "weak_dual"),
}


def cases(name, seed):
    """Same draw order as genesis12_eval_suite.run_scm_xii, with labels kept in the grader."""
    rng = np.random.default_rng(int(seed, 16))
    stress = name == "stress"
    for family in FAMILIES[name]:
        hetero = family == "hetero_merge"
        d = 7 if hetero else 6
        if family == "dense_diamond":
            edges = [(0, 1), (0, 2), (1, 3), (2, 3), (3, 4), (4, 5)]
        elif hetero:
            edges = [(0, 2), (1, 2), (2, 3), (3, 4), (3, 5), (5, 6)]
        elif name == "disjoint_scm":
            edges = [(0, 1), (0, 2), (1, 4), (2, 3), (3, 5)]
        else:
            edges = [(0, 1), (1, 2), (0, 3), (3, 4), (4, 5)]
        base = (
            "linear_dag"
            if family
            in (
                "extreme_10sd",
                "triple_root",
                "weight_drift",
                "hetero_merge",
                "weak_dual",
            )
            else family
        )
        arms = (
            ((), (0,), (0, 3), (0, 2, 4), (1, 3, 5), (2, 5))
            if stress
            else ((), (0,), (3,), (0, 3), (1, 4), (2, 5))
        )
        mag = (2.8, 4.0) if stress else (2.6, 3.8)
        mag = {"weak_dual": (1.8, 2.3), "extreme_10sd": (6.0, 8.0)}.get(family, mag)
        for system in range(1, 33 if name == "mech" else 25):
            weights = rng.uniform(0.45, 0.9, (d, d)) * rng.choice([-1.0, 1.0], (d, d))
            args = (rng, base, weights, edges)
            fit = _sim_xi(*args, 240, (), hetero=hetero)
            cal = np.stack([_sim_xi(*args, 24, (), hetero=hetero) for _ in range(39)])
            fitted = fit_scm_models(fit, edges)
            scores = np.stack(
                [score_scm_block(fitted, row, mode="bma_student_t")[0] for row in cal]
            )
            for arm in arms:
                shared = family == "latent_confounded" and arm == (2, 5)
                obs = _sim_xi(
                    *args,
                    24,
                    () if shared else arm,
                    latent_pair=arm if shared else None,
                    mag_range=mag,
                    weight_drift=0.08 if family == "weight_drift" else 0.0,
                    hetero=hetero,
                )
                inputs = {
                    "fit": fit,
                    "calibration": cal,
                    "observed": obs,
                    "edges": edges,
                    "mode": "bma_student_t",
                    "alpha": 0.025,
                    "fitted": fitted,
                    "cal_scores_cached": scores,
                    "suppress_confounded_roots": True,
                }
                yield family, system, arm, shared, inputs, weights


def extension(inputs, weights, system):
    """Ask about the same two largest marginal shifts under both methods.

    The two terminal nodes are the original published generator's *simulated*
    perturbation sites. Their identity never sets the evidence request keys.
    """
    rng = np.random.default_rng([13, system])
    args = (rng, "latent_confounded", weights, inputs["edges"])
    targets = (2, 5)
    baseline = _sim_xi(*args, 24, ())
    baseline[:, list(targets)] += 2.8
    rows = {}
    for kind in ("stochastic_shared", "constant_shared", "independent"):
        shared = kind == "stochastic_shared"
        obs = inputs["observed"] if shared else baseline
        fit = inputs["fit"]
        signal = np.abs(np.median(obs, axis=0) - np.median(fit, axis=0)) / fit.std(
            axis=0
        )
        request = sorted(int(j) for j in np.argsort(-signal)[:2])
        windows = {}
        for j in request:
            block = _sim_xi(*args, 24, (), latent_pair=targets if shared else None)
            if not shared:
                for node in targets:
                    if kind != "independent" or j != node:
                        block[:, node] += 2.8
            windows[j] = block
        obs_inputs = {**inputs, "observed": obs}
        old = localize_scm(**obs_inputs)
        new = localize_scm(
            **obs_inputs, partial_identification=True, isolation_windows=windows
        )
        restored = {
            j: localize_scm(**{**inputs, "observed": x}).selected
            for j, x in windows.items()
        }
        old_verified = set(old.selected) == set(request) and all(
            set(restored[j]) == set(old.selected) - {j} for j in request
        )
        rows[kind] = {
            "requested": request,
            "legacy_observation_only": old.selected,
            "legacy_restoration_consistency": old_verified,
            "candidate_localized": new.localized_nodes,
            "candidate_selected": new.selected,
            "candidate_certified": new.independent_certified,
            "candidate_factor": new.shared_factor_evidence,
        }
        if shared:
            # A separate longer passive observation arm. Restoration data is never reused.
            follow = _sim_xi(*args, 72, (), latent_pair=targets)
            long_cal = np.stack([_sim_xi(*args, 96, ()) for _ in range(39)])
            long_inputs = {
                **inputs,
                "observed": np.vstack((obs, follow)),
                "calibration": long_cal,
                "cal_scores_cached": None,
            }
            long_new = localize_scm(**long_inputs, partial_identification=True)
            long_old = localize_scm(**long_inputs)
            rows[kind]["longer_96_rows"] = {
                "legacy_selected": long_old.selected,
                "candidate_selected": long_new.selected,
                "candidate_factor": long_new.shared_factor_evidence,
            }
    return rows


def grade(name, seed):
    counts = {
        method: Counter()
        for method in ("legacy", "legacy_anomalies", "localized", "supported")
    }
    controls = []
    by_family = {family: Counter() for family in FAMILIES[name]}
    cpu = Counter()
    for family, system, arm, shared, inputs, weights in cases(name, seed):
        start = time.process_time()
        old = localize_scm(**inputs)
        mid = time.process_time()
        new = localize_scm(**inputs, partial_identification=True)
        cpu["legacy"] += mid - start
        cpu["candidate"] += time.process_time() - mid
        for method, result, predicted in (
            ("legacy", old, old.selected),
            ("legacy_anomalies", old, old.anomaly_nodes),
            ("localized", new, new.localized_nodes),
            ("supported", new, new.selected),
        ):
            c = counts[method]
            c["n"] += 1
            localization = method in ("localized", "legacy_anomalies")
            covered = localization or result.identifiability_status == "IDENTIFIABLE"
            c["covered"] += covered
            if shared and not localization:
                c["false_shared_certifications"] += bool(predicted)
                correct = not predicted and result.shared_driver_possible
            else:
                c["tp"] += len(set(predicted) & set(arm))
                c["fp"] += len(set(predicted) - set(arm))
                c["fn"] += len(set(arm) - set(predicted))
                correct = predicted == arm
                if not shared:
                    c["identifiable_n"] += 1
                    c["identifiable_exact"] += correct
            c["exact"] += correct
            c["covered_exact"] += covered and correct
            by_family[family][method] += correct
        if shared:
            z = old.residuals_obs[:, list(arm)]
            controls.append(
                {
                    "system": system,
                    "legacy_selected": old.selected,
                    "legacy_flagged_shared": old.shared_driver_possible,
                    "legacy_log_bf": round(_latent_pair_bayes_factor(*z.T)[0], 4),
                    "residual_variances": np.var(z, axis=0, ddof=1).round(4).tolist(),
                    "leading_eigenvalue": round(
                        float(np.linalg.eigvalsh(np.cov(z.T))[-1]), 4
                    ),
                    "candidate_localized": new.localized_nodes,
                    "candidate_selected": new.selected,
                    "status": new.identifiability_status,
                    "extension": extension(inputs, weights, system),
                }
            )
    for c in counts.values():
        c["abstained"] = c["n"] - c["covered"]
        for metric, num, den in (
            ("accuracy", c["exact"], c["n"]),
            ("coverage", c["covered"], c["n"]),
            ("selective_accuracy", c["covered_exact"], c["covered"]),
            ("precision", c["tp"], c["tp"] + c["fp"]),
            ("recall", c["tp"], c["tp"] + c["fn"]),
            ("f1", 2 * c["tp"], 2 * c["tp"] + c["fp"] + c["fn"]),
        ):
            c[metric] = round(num / den, 5) if den else None
    output = {
        "counts": counts,
        "exact_by_family": by_family,
        "scoring_cpu_seconds": dict(cpu),
    }
    if controls:
        output["shared_controls"] = controls
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=Path, default=Path(".venv/g12/seeds_xii2.json"))
    parser.add_argument(
        "--output", type=Path, default=ROOT / "genesis_xiii/scm_replay.json"
    )
    args = parser.parse_args()
    seeds = json.loads(args.seeds.read_text(encoding="utf-8"))
    design = json.loads((ROOT / "genesis_xii/design.json").read_text(encoding="utf-8"))
    baseline = json.loads(
        (ROOT / "genesis_xii/suite_results_xii2.json").read_text(encoding="utf-8")
    )
    results = {"classification": "EXPOSED_REGRESSION_ONLY"}
    for name in FAMILIES:
        key = name + "_xii2"
        if (
            hashlib.sha256(seeds[key].encode()).hexdigest()
            != design["seed_commitments_xii2_sha256"][key]
        ):
            raise ValueError(f"historical seed mismatch for {key}")
        summary = grade(name, seeds[key])
        expected = baseline[f"scm_{name.split('_')[0]}_xii2"]["summary"][
            "g12_ident_gated"
        ]["by_family"]
        if any(
            row["legacy"] != expected[family]["exact"]
            for family, row in summary["exact_by_family"].items()
        ):
            raise ValueError(
                "historical family accuracy differs from published results"
            )
        print(name, summary["counts"], flush=True)
        results[name] = summary
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
