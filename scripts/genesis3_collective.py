"""Offline bounds on the information in frozen referral bits. Run as a module."""

import hashlib
import json
import time
from itertools import product
from pathlib import Path

import numpy as np
import scipy
from scipy.optimize import Bounds, LinearConstraint, milp

HISTORY = Path("docs/engineering/titan_genesis_ii")
PINS = {
    "W4_COLLECTIVE_ADJUDICATION.json": "634aadea95a38265afa53bc98b76690d9feda4b0d7e5ec159c493dce5497ba3a",
    "W4_ROUND2_ADJUDICATION.json": "b4b6c09d5f4c246c166debf43de5e10b11e7c761da856a4d6c74dc960f942aaa",
}


def bounds(n, counts, disagreements):
    """Use only TP/FP totals and Hamming distances on two classes of n each.

    Every possible vector has integer incident and normal multiplicities.
    One bit per vector chooses its response for *both* classes. The last two
    blocks count accepted incidents and normals, linearizing count * response.
    Maximize jointly over compatible tables and all deterministic decoders.
    """
    k = len(counts)
    if not 1 <= k <= 8 or not 1 <= n <= 12:
        raise ValueError("outside bounded study")
    patterns = np.array(list(product((0, 1), repeat=k)))
    m = len(patterns)
    pos, neg, accept, tp, fp = np.eye(5 * m, dtype=int).reshape(5, m, -1)
    rows = [pos.sum(axis=0), neg.sum(axis=0)]
    totals = [n, n]
    for i, (hits, false) in enumerate(counts):
        rows.extend((patterns[:, i] @ pos, patterns[:, i] @ neg))
        totals.extend((hits, false))
    for i, j, changed in disagreements:
        rows.append((patterns[:, i] != patterns[:, j]) @ (pos + neg))
        totals.append(changed)
    matrix = np.array(rows)
    upper = np.repeat([n, n, 1, n, n], m)
    for block, selected in ((pos, tp), (neg, fp)):
        # selected <= count, selected <= n * bit, count - selected <= n * (1-bit)
        matrix = np.vstack(
            (
                matrix,
                selected - block,
                selected - n * accept,
                block - selected + n * accept,
            )
        )
    limits = np.r_[totals, np.tile(np.repeat([0, 0, n], m), 2)]
    lower = np.r_[totals, np.full(6 * m, -np.inf)]

    def solve(objective, cap=n):
        a = np.vstack((matrix, fp.sum(axis=0)))
        lo, hi = np.r_[lower, -np.inf], np.r_[limits, cap]
        result = milp(
            objective,
            integrality=1,
            bounds=Bounds(0, upper),
            constraints=LinearConstraint(a, lo, hi),
            options={"mip_rel_gap": 0.0, "time_limit": 5.0},
        )
        if result.status == 2:
            raise ValueError("infeasible aggregate counts")
        if not result.success:
            raise RuntimeError(result.message)
        x = np.rint(result.x).astype(int)
        values = a @ x
        value = int(objective @ x)
        if (
            np.any((values < lo) | (values > hi))
            or np.any((x < 0) | (x > upper))
            or abs(value - result.mip_dual_bound) > 1e-6
        ):
            raise ArithmeticError("unverified integer optimum")
        return value

    return {
        "shared_misses": [solve(pos[0]), -solve(-pos[0])],
        "shared_nonreferrals_on_normals": [solve(neg[0]), -solve(-neg[0])],
        "tp_ceiling_by_fp_cap": [-solve(-tp.sum(axis=0), cap) for cap in range(n + 1)],
    }


def historical(name):
    data = (HISTORY / name).read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != PINS[name]:
        raise ValueError("historical receipt changed")
    return json.loads(data)


def panel(metrics, comparisons, names):
    counts = [(metrics[key]["tp"], metrics[key]["fp"]) for key in names]
    changes = [
        (names.index(ref), names.index(key), diff["changed_alert_decisions"])
        for ref, pairs in comparisons.items()
        for key, diff in pairs.items()
        if key in names
    ]
    if any(
        metrics[key]["tp"] + metrics[key]["fn"] != 12
        or metrics[key]["fp"] + metrics[key]["tn"] != 12
        for key in names
    ):
        raise ValueError("unexpected class sizes")
    return {
        "arms": names,
        "distance_constraints": len(changes),
        **bounds(12, counts, changes),
    }


def study():
    first = historical("W4_COLLECTIVE_ADJUDICATION.json")
    second = historical("W4_ROUND2_ADJUDICATION.json")
    m1 = first["held_metrics_all_80_arms"]
    m2 = second["full_held_confusion_all_90_arms"]
    c1 = {
        "card:dependence": first["paired_differences_primary_dependence"],
        "card:regularized": first["paired_differences_regularized"],
    }
    c2 = {"semantic:conditional": second["primary_conditional_pair_differences"]}
    core = ["regularized", "simple_mean", "simple_max", "strict_majority"]
    names1 = ["card:" + key for key in ["dependence", *core]]
    names2 = [
        "semantic:conditional",
        "semantic:simple_mean",
        "semantic:strict_majority",
    ]
    copies = [
        "semantic:" + key
        for key in (
            "regularized",
            "dependence",
            "simple_max",
            "family:traces",
            "strongest_dev",
        )
    ]
    if any(
        c2["semantic:conditional"][key]["changed_alert_decisions"] != 0
        for key in copies
    ):
        raise ValueError("cannot collapse distinct decisions")
    if m2["semantic:family:logs"]["positive_alerts"] != 0:
        raise ValueError("log bit is no longer constant")

    return {
        "baseline": "15940cf4c43699b3f93013fe9b31134531563528",
        "scope": "Retrospective OPS-Lite aggregate referral decisions only. Each round has 12 injected and 12 normal windows. No case data, scores, fitting, threshold changes or new evaluation.",
        "inputs_lf_sha256": PINS,
        "round1": {
            "fused_bits": panel(m1, c1, names1),
            "proof": "Mean, max and regularized fire only where dependence fires. Each disagreement count equals the difference in alert totals. Outside dependence, only majority can distinguish windows. Its positive bit there costs at least 5 minus 1 false referrals and its negative bit costs at least 12 minus 5 minus 1. Up to three false referrals therefore allow at most the seven dependence hits. Historical strongest already has seven hits at zero false referrals.",
            "comparators": {
                key: m1[key]
                for key in [*names1, "historical:strongest", "native:best_dev"]
            },
            "decision": first["status"],
        },
        "round2": {
            "fused_bits": panel(m2, c2, names2),
            "proof": [
                "Mean differs from conditional only by removing its two false referrals. Majority differs only by losing two hits and adding one false referral. This follows because each Hamming distance equals the sum of absolute TP and FP differences.",
                "The all-zero fused vector thus contains nine incidents outside conditional and nine normals outside majority. A deterministic rule accepting any of these nine incidents also accepts all nine normals.",
                "Metrics and conditional share (20 + 5 - 15) / 2 = 5 alerts. Metrics therefore contains every conditional alert, leaving seven more incidents with metrics alone. At least 10 minus 3 normals have that same pattern. With up to five false referrals even all producer bits allow at most 12 minus 7 hits. Previous card dependence achieved eight hits at five false referrals.",
            ],
            "identical_to_conditional": copies,
            "constant_zero": "semantic:family:logs",
            "with_individual_producer_bits": panel(
                m2, c2, names2 + ["semantic:family:metrics"]
            ),
            "comparators": {
                key: m2[key]
                for key in [
                    *names2,
                    "semantic:family:metrics",
                    "previous:card:dependence",
                    "previous:native:best_dev",
                ]
            },
            "decision": second["status"],
        },
        "method": "Integer counts by class and referral pattern match each listed TP/FP and every published distance to the panel reference (also regularized in round one). Bounds use these constraints only. All-zero cell extrema give shared misses and shared normal nonreferrals. Array index is maximum false referrals from 0 through 12. Each entry maximizes TP over compatible tables and one binary choice per pattern shared across classes.",
        "limits": "Optimistic ceilings may use different tables per cap. No decoder is learned or emitted. No sampling interval or transfer inference. Missing outputs count as nonreferrals only. Continuous scores, provenance, system identity, new evidence and randomized rules lie outside the bound. Native roles have different inputs.",
        "interpretation": "Retain frozen rejections. Reweighting the same referral bits cannot close the second-round gap at the old false-referral burden. A future study needs information that separates those identical vectors and fresh disjoint evaluation.",
        "references": {
            "shared errors as motivation only": "https://proceedings.mlr.press/v267/kim25e.html",
            "event pattern optimization": "https://doi.org/10.4230/LIPIcs.ESA.2026.129",
            "integer solver": "https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.milp.html",
        },
        "promotion_eligible": False,
        "production_accepted": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    wall, cpu = time.perf_counter(), time.process_time()
    report = study()
    report["cost"] = {
        "wall_seconds": time.perf_counter() - wall,
        "cpu_seconds": time.process_time() - cpu,
        "scipy": scipy.__version__,
        "scope": "aggregate audit after imports, excluding serialization",
    }
    print(json.dumps(report, indent=2, allow_nan=False))
