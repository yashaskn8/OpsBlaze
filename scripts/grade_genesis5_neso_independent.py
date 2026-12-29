"""Independent aggregation of pinned NESO forecasts; no fitting, tuning or source download."""

import argparse
import json
from pathlib import Path

import numpy as np

from scripts.grade_genesis5_custody import V, sha, write


def audit(root):
    def checked(name, pin):
        p = root / name
        if sha(p.read_bytes()) != pin:
            raise ValueError("sealed file mismatch")
        return p

    hourly = checked(
        "hourly_root_only.json",
        "abd9662b03766ae1fd65d20eb7b23b47b5a0364dc9b6186ea28d829dab0fd4e3",
    )
    p = checked(
        "predictions_root_only.npz",
        "957d110e08c57822356a990e2377f72035581fee7624df2024ec8ed695d7df6f",
    )
    x = np.asarray(json.loads(hourly.read_bytes()))
    if len(x) != 8784:
        raise ValueError("annual shape")
    orig = np.array(
        [
            (len(x) // 168 - 24 + w) * 168 + 6 * (w % 7 + 7 * j)
            for w in range(24)
            for j in range(4)
        ]
    )
    target = np.array([[x[t + h - 1] for h in (1, 3, 6)] for t in orig])
    cost = json.loads((root / "costs_root_only.json").read_bytes())
    orig_report = json.loads((root / "aggregate_grade.json").read_bytes())
    scores = {}
    weeks = {}
    with np.load(p, allow_pickle=False) as npz:
        for k in npz.files:
            a = npz[k]
            if a.shape != (96, 3, 3) or not np.isfinite(a).all():
                raise ValueError("incorrect shape")
            point, lo, hi = a.transpose(2, 0, 1)
            if np.any((lo < 0) | (lo > point) | (point > hi)):
                raise ValueError("interval invalid")
            diff = np.abs(target - point)
            wi = (
                hi
                - lo
                + np.where(target < lo, 20 * (lo - target), 0)
                + np.where(target > hi, 20 * (target - hi), 0)
            )
            hit = (target >= lo) & (target <= hi)
            m = dict(
                mae=float(diff.mean()),
                winkler90=float(wi.mean()),
                coverage90=float(hit.mean()),
                by_horizon_coverage=hit.mean(axis=0).tolist(),
                worst_mae=float(np.max(diff.mean(axis=0))),
            )
            for label in ("mae", "winkler90", "coverage90"):
                if not np.isclose(
                    m[label], orig_report["methods"][k]["all"][label], rtol=1e-12
                ):
                    raise ValueError("published aggregation mismatch")
            scores[k] = m
            weeks[k] = np.array(
                [diff.reshape(24, -1).mean(axis=1), wi.reshape(24, -1).mean(axis=1)]
            )
        scaling = np.array([max(1, max(x[t - 500 : t])) for t in orig])
        parity = float(
            (abs(npz["candidate"] - npz["IV"]) / scaling[:, None, None]).max()
        )
    ix = np.random.default_rng(915933963).integers(0, 24, (4000, 24))
    paired = {}
    for k, w in weeks.items():
        if k in ("candidate", "IV"):
            continue  # equivalent computation is not an efficacy competitor
        delta = weeks["candidate"] - w
        ci = np.quantile(delta[:, ix].mean(axis=2), [0.025, 0.975], axis=1).T
        for j, l in enumerate(("mae", "winkler90")):
            if not np.allclose(
                ci[j], orig_report["paired_95"][k][l], rtol=1e-10, atol=1e-10
            ):
                raise ValueError("uncertainty mismatch")
        paired[k] = ci.tolist()
    c = scores["candidate"]
    g = dict(
        equivalence=parity <= 1e-9,
        non_equiv_superiority=all(
            all(q[1] < 0 for q in vals) for vals in paired.values()
        ),
        all_horizon_coverage=all(
            0.85 <= v <= 0.95 for v in (c["coverage90"], *c["by_horizon_coverage"])
        ),
        native_worst_mae=c["worst_mae"] <= scores["incumbent"]["worst_mae"],
        speed_native=cost["candidate"]["p95_ms"] <= cost["incumbent"]["p95_ms"],
        allocation=cost["candidate"]["peak_traced_bytes"]
        <= 0.5 * cost["IV"]["peak_traced_bytes"],
        speed_IV=all(
            cost["candidate"][k] <= 1.25 * cost["IV"][k] for k in ("p50_ms", "p95_ms")
        ),
    )
    out = dict(
        sealed_outputs=sha(p.read_bytes()),
        original_study=sha((root / "aggregate_grade.json").read_bytes()),
        origins=96,
        targets=288,
        endpoints=864,
        forecast_sha256="d5416de01fb5aed3e8d81e550db68d8d0ff9e4f9cd449862d6c854cc8356a4c7",
        scores=scores,
        paired_95=paired,
        gates=g,
        equivalence_max_normalized_delta=parity,
        interpretation="Engineering parity/efficiency only, not new predictive accuracy. Resource gates verified from independent timed run receipt, not separately re-timed. Source reconstructed in finalized archive chronology, not operational receipt chronology.",
    )
    print(
        write(V / "w6_neso_independent.json", out),
        g,
        [k for k, v in paired.items() if not all(q[1] < 0 for q in v)],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("custody", type=Path)
    audit(p.parse_args().custody)
