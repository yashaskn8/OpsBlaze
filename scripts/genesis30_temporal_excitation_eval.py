"""Disclosed excitation controls and equally informed dense IV baselines."""

from pathlib import Path
from collections import defaultdict
import argparse
import hashlib
import json
import numpy as np
from scripts.genesis20_temporal import _lag_views, matched_hypotheses
from scripts.genesis20_temporal_hierarchy import prepare_paired, hierarchical_hypotheses
from scripts.genesis20_temporal_paired import _aligned
from scripts.genesis30_temporal_excitation import excited_hypotheses


def dense_iv_graph(x, excitation, ticks, uticks, order=6, *, use_iv=True):
    """Full complete-row dense structural regression using the same known inputs.

    2SLS instruments all past visible states with recorded excitation lags.
    Keep current excitation columns as exogenous regressors. HAC moments use
    actual tick differences and do not concatenate rows across outages.
    """
    n, d = x.shape
    h = _lag_views(x, ticks, 1.0, order)
    u = [
        np.column_stack(
            [_aligned(excitation[:, j], uticks, ticks - k) for j in range(d)]
        )
        for k in range(order + 5)
    ]
    # Full state history is a common design; no oracle parent restriction.
    X = np.column_stack([np.ones(n), u[0], *h[1 : order + 1]])
    Z = np.column_stack([np.ones(n), *u])
    out = set()
    for j in range(d):
        mask = (
            np.isfinite(X).all(axis=1)
            & np.isfinite(Z).all(axis=1)
            & np.isfinite(x[:, j])
        )
        rows = np.flatnonzero(mask)
        if len(rows) < max(100, 4 * Z.shape[1]):
            continue
        design = X[rows]
        iv = Z[rows]
        y = x[rows, j]
        if use_iv:
            coeff, _, rank, _ = np.linalg.lstsq(iv, design, rcond=None)
            if rank != iv.shape[1]:
                continue
            fitted = iv @ coeff
        else:
            fitted = design
        gram = fitted.T @ design
        if np.linalg.cond(gram) > 1.0e8:
            continue
        beta = np.linalg.solve(gram, fitted.T @ y)
        error = y - design @ beta
        moments = fitted * error[:, None]
        C = moments.T @ moments
        rt = ticks[rows]
        width = max(8, int(len(rows) ** (1 / 3)))
        for lag in range(1, width + 1):
            ptr = np.searchsorted(rt, rt - lag)
            good = np.flatnonzero((ptr < len(rt)) & (ptr < np.arange(len(rt))))
            good = good[rt[ptr[good]] == rt[good] - lag]
            cross = moments[good].T @ moments[ptr[good]]
            C += (1 - lag / (width + 1)) * (cross + cross.T)
        inv = np.linalg.inv(gram)
        se = np.sqrt(np.maximum(np.diag(inv @ C @ inv.T), 1.0e-10))
        relevant = np.flatnonzero(np.abs(beta[1 + d :]) >= 4 * se[1 + d :])
        out.update((int(i % d), j, int(1 + i // d)) for i in relevant if i % d != j)
    return frozenset(out)


def systems(seed=482397):
    rng = np.random.default_rng(seed)
    for family in ("direct_hidden_colored", "stable_feedback", "masked_filter"):
        for _ in range(8):
            n = 1400
            d = 4
            u = rng.normal(size=(n, d))
            z = rng.normal(size=n)
            err = rng.normal(size=(n, d)) * 0.55
            x = np.zeros((n, d))
            gain = rng.uniform(0.95, 1.45, d)
            ar = rng.uniform(0.18, 0.34, d)
            for t in range(1, n):
                z[t] += 0.55 * z[t - 1]
                err[t] += 0.48 * err[t - 1]
            edges = [(0, 1, 2), (1, 2, 3), (2, 3, 1)]
            if family == "stable_feedback":
                edges += [(2, 1, 1), (0, 2, 2)]
            weights = rng.choice([-1, 1], len(edges)) * rng.uniform(
                0.38, 0.57, len(edges)
            )
            if family != "stable_feedback":
                weights *= 1.3
            for t in range(4, n):
                x[t] = gain * u[t] + ar * x[t - 1] + err[t]
                x[t, 0] += 0.8 * z[t - 1]
                x[t, 1] -= 0.85 * z[t - 3]
                for (a, b, k), c in zip(edges, weights, strict=True):
                    x[t, b] += c * x[t - k, a]
            # Known exact pre-export state and stable normalized recorder
            # supplied only in this predeclared arm, to every method alike.
            raw = None
            poles = None
            keep = np.arange(n)
            exp = x.copy()
            if family == "masked_filter":
                poles = (0.44, 0.68)
                raw = x[:, [0, 1]].copy()
                for j, p in enumerate(poles):
                    for t in range(1, n):
                        exp[t, j] = p * exp[t - 1, j] + (1 - p) * x[t, j]
                raw[rng.random(raw.shape) < 0.08] = np.nan
                exp[rng.random(exp.shape) < 0.025] = np.nan
                keep = np.flatnonzero(rng.random(n) > 0.05)
                raw = raw[keep]
            yield family, exp[keep], u, keep, np.arange(n), raw, poles, gain, set(edges)


def evaluate(path):
    scores = defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0]))
    statuses = defaultdict(int)
    dig = {}
    inp = hashlib.sha256()
    n = 0
    for family, x, u, t, ut, raw, poles, gains, truth in systems():
        kw = dict(timestamps=t)
        if raw is not None:
            kw.update(
                raw=raw,
                channel=(0, 1),
                raw_timestamps=t,
                evidence_verified=True,
                recurrence_verified=True,
                declared_poles=poles,
            )
            pre = prepare_paired(
                x,
                raw,
                (0, 1),
                timestamps=t,
                raw_timestamps=t,
                evidence_verified=True,
                recurrence_verified=True,
                declared_poles=poles,
            )
            actual = pre.values
            observed = hierarchical_hypotheses(
                x,
                raw,
                (0, 1),
                timestamps=t,
                raw_timestamps=t,
                evidence_verified=True,
                recurrence_verified=True,
                declared_poles=poles,
            ).edge_lags
        else:
            actual = x
            observed = matched_hypotheses(x, timestamps=t).edge_lags
        r = excited_hypotheses(
            x,
            u,
            excitation_timestamps=ut,
            state_scope_verified=True,
            excitation_scope_verified=True,
            white_excitation_verified=True,
            noninformative_missingness=True,
            known_gains=gains,
            **kw,
        )
        dense = dense_iv_graph(actual, u, t, ut)
        ols = dense_iv_graph(actual, u, t, ut, use_iv=False)
        full_intervals = frozenset(
            (a, b, k) for a, b, k, lo, hi in r.intervals if lo > 0 or hi < 0
        )
        methods = {
            "observation_only_different_info": observed,
            "same_info_dense_IV": dense,
            "same_info_dense_OLS": ols,
            "full_moment_intervals": full_intervals,
            "I_point": r.edge_lags,
            "I_supported": r.supported_edges,
        }
        n += 1
        statuses[r.status] += 1
        for arr in (x, u, t, ut):
            inp.update(arr.tobytes())
        for label, g in methods.items():
            dig.setdefault(label, hashlib.sha256()).update(str(sorted(g)).encode())
            vals = [int(g == truth), len(g & truth), len(g - truth), len(truth - g)]
            for key in ("all", family):
                scores[key][label] = [
                    a + b for a, b in zip(scores[key][label], vals, strict=True)
                ]
        path.write_text(
            json.dumps(
                dict(
                    scope="authored disclosed controlled excitation, not natural or fresh independent",
                    n=n,
                    columns=["exact", "tp", "fp", "fn"],
                    groups={k: dict(v) for k, v in scores.items()},
                    statuses=dict(statuses),
                    input_sha256=inp.hexdigest(),
                    prediction_sha256={k: v.hexdigest() for k, v in dig.items()},
                    candidate_sha256=hashlib.sha256(
                        (
                            Path(__file__).parent / "genesis30_temporal_excitation.py"
                        ).read_bytes()
                    ).hexdigest(),
                ),
                indent=2,
            )
            + "\n"
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    evaluate(p.parse_args().path)
