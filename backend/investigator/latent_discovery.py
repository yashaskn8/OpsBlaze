"""Generalizable hidden common-cause discovery via FCI/PAG-style conditional independence.

Two modes:
1. Continuous telemetry (`discover_latent_pag`): Fisher-z partial-correlation CI testing
   to build an undirected skeleton, orient unshielded colliders (v-structures), propagate
   deterministic orientation rules, and flag bidirected <-> latent-confounder candidates
   when residual innovations co-move beyond parent conditioning.
2. Discrete service/evidence mode (`classify_common_cause_structure`): distinguishes
   independent simultaneous faults, observed shared roots, unobserved shared dependencies
   (1-hop or multi-hop), undeclared latent confounders, feedback loops, and incidental
   noncausal correlations, emitting competing explanations and minimal discriminating
   evidence/intervention requests.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from functools import lru_cache
from statistics import NormalDist
from typing import Any

import numpy as np

from backend.investigator.rank_statistics import average_rank_correlation


@dataclass(frozen=True)
class PAGResult:
    variables: tuple[str, ...]
    skeleton_edges: tuple[tuple[str, str], ...]
    directed_edges: tuple[tuple[str, str], ...]
    bidirected_latent_edges: tuple[tuple[str, str], ...]
    undirected_ambiguous: tuple[tuple[str, str], ...]
    separating_sets: dict[tuple[str, str], tuple[str, ...]]
    minimal_intervention_targets: tuple[str, ...]
    delayed_latent_edges: tuple[tuple[str, str, int, float], ...] = ()
    low_rank_eigen_excess: float = 0.0
    ambiguity_status: str = "IDENTIFIABLE"


def _partial_corr(corr: np.ndarray, i: int, j: int, cond: tuple[int, ...]) -> float:
    """Compute exact partial correlation r(i, j | cond) from correlation matrix."""
    if not cond:
        return float(np.clip(corr[i, j], -0.999999, 0.999999))
    idx = [i, j, *cond]
    sub = corr[np.ix_(idx, idx)]
    # Regularize gently against near-collinearity.
    sub = sub + np.eye(len(idx), dtype=float) * 1e-6
    try:
        prec = np.linalg.inv(sub)
    except np.linalg.LinAlgError:
        return math.nan
    denom = float(math.sqrt(max(prec[0, 0] * prec[1, 1], 1e-12)))
    return float(np.clip(-prec[0, 1] / denom, -0.999999, 0.999999))


def _validated_alpha(alpha: float) -> float:
    """Validate the actual requested significance level, not a nearby bucket."""
    try:
        value = float(alpha)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("alpha must be finite and in (0, 1)") from exc
    if not math.isfinite(value) or not 0.0 < value < 1.0:
        raise ValueError("alpha must be finite and in (0, 1)")
    return value


def _fisher_z_independent(r: float, n: int, cond_size: int, alpha: float) -> bool:
    """Two-sided Fisher-z test, with the actual normal-approximation tail.

    Failure to reject zero correlation is statistical evidence only, not
    proof of causal independence.
    """
    alpha = _validated_alpha(alpha)
    df = n - cond_size - 3
    if df <= 3 or not math.isfinite(r) or not -1.0 < r < 1.0:
        return False
    z = abs(math.atanh(r)) * math.sqrt(df)
    # erfc is the exact two-sided standard-normal survival expression and
    # remains well-conditioned for small alpha.
    return math.erfc(z / math.sqrt(2.0)) >= alpha


def _spearman_matrix(data: np.ndarray) -> np.ndarray:
    """Rank associations with tied telemetry grouped at its measured value."""
    return average_rank_correlation(data)


def discover_latent_pag(
    data: np.ndarray,
    variables: list[str] | tuple[str, ...] | None = None,
    *,
    alpha: float = 0.01,
    max_cond_size: int = 3,
    known_residuals: np.ndarray | None = None,
    latent_resid_threshold: float = 0.45,
    max_lag: int = 2,
    nonlinear_rank: bool = True,
) -> PAGResult:
    """FCI-inspired skeleton + collider orientation + residual latent-confounder PAG.

    Never certifies a hidden cause solely from marginal correlation: requires either
    an unshielded collider/discriminating residual co-movement after conditioning on
    parents/separators.
    """
    if data.ndim != 2 or not np.isfinite(data).all():
        raise ValueError("expected finite 2D matrix (n_samples, n_vars)")
    n, d = data.shape
    if n < 20 or not 2 <= d <= 32:
        raise ValueError("need >=20 samples and 2..32 variables")
    names = tuple(variables) if variables is not None else tuple(f"v{i}" for i in range(d))
    if len(names) != d:
        raise ValueError("variables length must match columns")
    alpha = _validated_alpha(alpha)
    half_alpha = alpha * 0.5
    critical_z = -NormalDist().inv_cdf(half_alpha) if half_alpha > 0.0 else math.inf

    stds = data.std(axis=0)
    if np.any(stds < 1e-8):
        raise ValueError("constant variable column cannot enter CI test")
    corr = np.corrcoef(data, rowvar=False)

    # 1. Skeleton search via conditional independence (up to max_cond_size).
    if type(max_cond_size) is not int or max_cond_size < 0:
        raise ValueError("max_cond_size must be a nonnegative integer")
    adj: dict[int, set[int]] = {i: set(range(d)) - {i} for i in range(d)}
    sep: dict[tuple[int, int], tuple[int, ...]] = {}

    @lru_cache(maxsize=8192)
    def conditioned(cond: tuple[int, ...]) -> tuple[np.ndarray, bool] | None:
        # Test observability in the unregularized conditioner span first.
        # A duplicate sensor can have exactly zero conditional variance;
        # regularization may manufacture a finite-looking "independence".
        cross = corr[:, cond]
        control = corr[np.ix_(cond, cond)]
        try:
            eig, basis = np.linalg.eigh(control)
            if not np.isfinite(eig).all() or eig.min() < -1e-8:
                return None
            keep = eig > 1e-12
            coords = basis.T @ cross.T
            inconsistent = np.any(np.abs(coords[~keep]) > 1e-7, axis=0)
            reduced = coords[keep] / np.sqrt(eig[keep])[:, None]
            unregularized = corr - reduced.T @ reduced
            estimable = (np.isfinite(np.diag(unregularized))
                         & (np.diag(unregularized) > 1e-12) & ~inconsistent)
            full_rank = bool(keep.all())
            if full_rank:
                # Same regularized Schur complement as the existing pairwise
                # precision path, reused across all pairs with this set.
                regularized = control + np.eye(len(cond)) * 1e-6
                residual = corr + np.eye(d) * 1e-6 - cross @ np.linalg.solve(regularized, cross.T)
            else:
                # Redundant but consistent conditioners carry their span,
                # not extra independent information.
                residual = unregularized
        except np.linalg.LinAlgError:
            return None
        diag = np.diag(residual)
        with np.errstate(invalid="ignore", divide="ignore"):
            result = residual / np.sqrt(np.outer(diag, diag))
        result = np.clip(result, -0.999999, 0.999999)
        unsafe = ~estimable | ~np.isfinite(diag) | (diag <= 1e-12)
        result[unsafe, :] = np.nan
        result[:, unsafe] = np.nan
        return result, full_rank

    tests = 0
    # The default d<=32, size<=3 search is fully covered by this ceiling;
    # larger caller-requested searches fail rather than silently certify an
    # incomplete graph.
    max_tests = 2_500_000
    for k in range(min(max_cond_size, d - 2) + 1):
        eligible = False
        for i in range(d):
            for j in sorted(adj[i]):
                if j <= i or j not in adj[i]:
                    continue
                nbrs = sorted((adj[i] | adj[j]) - {i, j})
                if len(nbrs) < k:
                    continue
                eligible = True
                for cond in itertools.combinations(nbrs, k):
                    tests += 1
                    if tests > max_tests:
                        raise ValueError("conditional independence search exceeds work budget")
                    if cond:
                        cached = conditioned(cond)
                        if cached is None:
                            continue
                        matrix, full_rank = cached
                        r = float(matrix[i, j])
                        if not math.isfinite(r):
                            continue  # undefined variance cannot establish independence
                        # Near the threshold preserve the original full-rank
                        # pairwise precision computation.
                        df = n - k - 3
                        boundary = math.tanh(critical_z / math.sqrt(df)) if df > 3 else 1.0
                        if full_rank and abs(abs(r) - boundary) <= 1e-7:
                            r = _partial_corr(corr, i, j, cond)
                    else:
                        r = _partial_corr(corr, i, j, cond)
                    if _fisher_z_independent(r, n, k, alpha):
                        adj[i].discard(j)
                        adj[j].discard(i)
                        sep[(i, j)] = cond
                        sep[(j, i)] = cond
                        break
        # No deletions at the current order do NOT imply that a larger set
        # cannot separate a pair. Stop only when no pair can be tested here.
        if not eligible:
            break
    conditioned.cache_clear()

    # 2. Orient unshielded colliders (v-structures): i -> k <- j if i-k-j, i!~j, k not in sep(i,j).
    # Track arrowheads marks[a][b] = True means edge a *-> b has arrowhead at b.
    directed: set[tuple[int, int]] = set()
    bidirected: set[tuple[int, int]] = set()
    arrowheads: dict[tuple[int, int], bool] = {}

    for k in range(d):
        nbrs = sorted(adj[k])
        for i, j in itertools.combinations(nbrs, 2):
            if j in adj[i]:
                continue
            if k not in sep.get((i, j), ()):
                arrowheads[(i, k)] = True
                arrowheads[(j, k)] = True

    # 3. Check residual co-movement for bidirected <-> latent confounders using
    #    Fisher-z significance + Spearman monotone rank + time-delayed cross-lag + MP eigen excess.
    delayed_latent: list[tuple[str, str, int, float]] = []
    eigen_excess = 0.0
    if (known_residuals is not None and known_residuals.ndim == 2
            and known_residuals.shape[1] == d and known_residuals.shape[0] >= 8):
        rn = known_residuals.shape[0]
        # Missing or nonfinite observations cannot supply residual evidence.
        # Keep the complete measured columns; do not rank a NaN as a value.
        measured = np.isfinite(known_residuals).all(axis=0)
        r_stds = np.zeros(d, dtype=float)
        with np.errstate(over="ignore", invalid="ignore"):
            r_stds[measured] = known_residuals[:, measured].std(axis=0)
        ok_cols = np.flatnonzero(measured & np.isfinite(r_stds) & (r_stds >= 1e-6))
        n_pairs = max(1, len(ok_cols) * (len(ok_cols) - 1) // 2)
        z_crit = min(3.4, max(2.45, math.sqrt(2.0 * math.log(100.0 * n_pairs))))
        df_r = max(rn - 3, 1)
        spear = None
        if nonlinear_rank and len(ok_cols) >= 2:
            spear = np.zeros((d, d), dtype=float)
            spear[np.ix_(ok_cols, ok_cols)] = _spearman_matrix(known_residuals[:, ok_cols])
        for i, j in itertools.combinations(ok_cols.tolist(), 2):
            rp = float(np.corrcoef(known_residuals[:, i], known_residuals[:, j])[0, 1])
            rs = float(spear[i, j]) if spear is not None else 0.0
            best_r = max(abs(rp), abs(rs))
            z_stat = math.atanh(min(0.999, best_r)) * math.sqrt(df_r)
            # Genesis XII: two-half cross-window sign concordance boosts genuine mild stationary
            # confounders (e.g. r~0.35) without increasing false positives on clean nulls!
            half = rn // 2
            concordant_mild = False
            if half >= 20 and best_r >= 0.25 and rp * rs > 0.0:
                s1 = float(np.corrcoef(known_residuals[:half, i], known_residuals[:half, j])[0, 1])
                s2 = float(np.corrcoef(known_residuals[half:, i], known_residuals[half:, j])[0, 1])
                if s1 * s2 > 0.0 and min(abs(s1), abs(s2)) >= 0.16 and z_stat >= 3.0:
                    concordant_mild = True
            if best_r >= latent_resid_threshold or (best_r >= 0.30 and z_stat >= z_crit) or concordant_mild:
                bidirected.add((i, j))
            # Check time-delayed latent confounder across lags 1..max_lag.
            best_lag = (0, 0.0)
            for lag in range(1, max_lag + 1):
                if rn - lag < 8:
                    continue
                for s1, s2, sign_l in (
                    (known_residuals[:-lag, i], known_residuals[lag:, j], lag),
                    (known_residuals[lag:, i], known_residuals[:-lag, j], -lag),
                ):
                    if s1.std() < 1e-6 or s2.std() < 1e-6:
                        continue
                    rl = float(np.corrcoef(s1, s2)[0, 1])
                    if abs(rl) > abs(best_lag[1]):
                        best_lag = (sign_l, rl)
            if abs(best_lag[1]) >= max(0.35, latent_resid_threshold - 0.05):
                z_lag = math.atanh(min(0.999, abs(best_lag[1]))) * math.sqrt(max(rn - abs(best_lag[0]) - 3, 1))
                if z_lag >= z_crit:
                    bidirected.add((i, j))
                    delayed_latent.append((names[i], names[j], best_lag[0], round(best_lag[1], 4)))
        if len(ok_cols) >= 2:
            sub = known_residuals[:, ok_cols]
            z_sub = (sub - sub.mean(axis=0)) / r_stds[ok_cols]
            rcorr = (z_sub.T @ z_sub) / max(rn - 1, 1)
            eigs = np.linalg.eigvalsh(rcorr)
            mp_upper = (1.0 + math.sqrt(len(ok_cols) / max(rn, 1))) ** 2
            eigen_excess = round(max(0.0, float(eigs[-1]) - mp_upper), 4)

    # 4. Classify skeleton edges using arrowheads (bidirectional -> latent <->, one -> directed, else undirected).
    skeleton: list[tuple[str, str]] = []
    undirected: list[tuple[str, str]] = []
    for i in range(d):
        for j in sorted(adj[i]):
            if j <= i:
                continue
            skeleton.append((names[i], names[j]))
            ai = arrowheads.get((j, i), False)
            aj = arrowheads.get((i, j), False)
            if ai and aj:
                bidirected.add((i, j))
            elif aj and not ai:
                directed.add((i, j))
            elif ai and not aj:
                directed.add((j, i))
            else:
                undirected.append((names[i], names[j]))

    # Simultaneous finite-sample collider evidence can be inconsistent with
    # an acyclic contemporaneous graph. Preserve the skeleton and ambiguity
    # instead of emitting cyclic arrows or choosing the first iteration order.
    def cycle_edges(edges: set[tuple[int, int]]) -> set[tuple[int, int]]:
        successors = {i: set() for i in range(d)}
        for u, v in edges:
            successors[u].add(v)
        cyclic = set()
        for u, v in edges:
            seen = {v}
            pending = [v]
            while pending:
                node = pending.pop()
                if node == u:
                    cyclic.add((u, v))
                    break
                for nxt in successors[node] - seen:
                    seen.add(nxt)
                    pending.append(nxt)
        return cyclic

    def pair(u: int, v: int) -> tuple[int, int]:
        return min(u, v), max(u, v)

    und_set = {(names.index(u), names.index(v)) for u, v in undirected}
    initial_cycles = cycle_edges(directed)
    blocked = {pair(u, v) for u, v in initial_cycles}
    directed -= initial_cycles
    und_set.update(blocked)

    # Meek R1 proposals use a stable graph snapshot; contradictory directions
    # or new cycle-closing proposals remain unresolved. Accepted orientations
    # are acyclic before each round, so no supported earlier arrow is removed
    # merely to make a later proposal fit.
    while True:
        proposals: dict[tuple[int, int], set[tuple[int, int]]] = {}
        for a, b in sorted(directed):
            for u, v in sorted(und_set - blocked):
                c = v if u == b else (u if v == b else -1)
                if c < 0 or c == a or c in adj[a]:
                    continue
                proposals.setdefault(pair(b, c), set()).add((b, c))
        conflicting = {key for key, opts in proposals.items() if len(opts) != 1}
        blocked.update(conflicting)
        proposed = {next(iter(opts)) for key, opts in proposals.items() if key not in blocked}
        cyclic_new = cycle_edges(directed | proposed) & proposed
        blocked.update(pair(u, v) for u, v in cyclic_new)
        accepted = proposed - cyclic_new
        if not accepted:
            break
        directed.update(accepted)
        und_set.difference_update(pair(u, v) for u, v in accepted)

    # Intervention targets: endpoints of unresolved undirected or bidirected edges.
    targets = sorted({
        names[x] for pair in bidirected for x in pair
    } | {
        names[x] for pair in und_set for x in pair
    })
    sep_named = {(names[i], names[j]): tuple(names[c] for c in cs) for (i, j), cs in sorted(sep.items()) if i < j}
    ambiguity = (
        "LATENT_CONFOUNDING_DETECTED" if bidirected
        else ("MARKOV_EQUIVALENCE_CLASS_AMBIGUOUS" if und_set else "IDENTIFIABLE")
    )
    return PAGResult(
        variables=names,
        skeleton_edges=tuple(sorted(skeleton)),
        directed_edges=tuple(sorted((names[u], names[v]) for u, v in directed)),
        bidirected_latent_edges=tuple(sorted((names[min(u, v)], names[max(u, v)]) for u, v in bidirected)),
        undirected_ambiguous=tuple(sorted((names[min(u, v)], names[max(u, v)]) for u, v in und_set)),
        separating_sets=sep_named,
        minimal_intervention_targets=tuple(targets),
        delayed_latent_edges=tuple(delayed_latent),
        low_rank_eigen_excess=eigen_excess,
        ambiguity_status=ambiguity,
    )


def classify_common_cause_structure(
    *,
    degraded_services: list[str],
    typed_local_faults: dict[str, str],
    healthy_services: set[str],
    dependency_edges: list[tuple[str, str]] | tuple[tuple[str, str], ...],
    unavailable_services: set[str] | None = None,
    residual_correlations: dict[tuple[str, str], float] | None = None,
) -> dict[str, Any]:
    """Classify multi-service failure geometry and propose minimal discriminating checks."""
    unavail = unavailable_services or set()
    res_corr = residual_correlations or {}
    adj: dict[str, set[str]] = {}
    rev: dict[str, set[str]] = {}
    for caller, dep in dependency_edges:
        adj.setdefault(caller, set()).add(dep)
        rev.setdefault(dep, set()).add(caller)

    def _reach(start: str) -> set[str]:
        seen = {start}
        stack = [start]
        while stack:
            cur = stack.pop()
            for nxt in adj.get(cur, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        seen.discard(start)
        return seen

    deg = sorted(set(degraded_services))
    if len(deg) < 2:
        return {
            "classification": "SINGLE_OR_NONE",
            "identifiable": True,
            "competing_explanations": [],
            "minimal_discriminating_requests": [],
            "latent_candidates": [],
        }

    # This classification is scoped to the observed degraded set. A
    # conflicting health observation prevents an identifiable explanation.
    conflicts = sorted(set(deg) & healthy_services)
    if conflicts:
        return {
            "classification": "INCIDENTAL_OR_INSUFFICIENT",
            "identifiable": False,
            "competing_explanations": ["conflicting_health_observations"],
            "minimal_discriminating_requests": [
                {"kind": "service_health", "targets": conflicts, "goal": "reconcile_conflicting_health"},
            ],
            "latent_candidates": [],
        }
    scoped_typed = {s: typed_local_faults[s] for s in deg if s in typed_local_faults}

    # Check feedback loop between degraded generic services.
    generic = [s for s in deg if s not in scoped_typed]
    for a, b in itertools.combinations(generic, 2):
        if b in _reach(a) and a in _reach(b):
            return {
                "classification": "FEEDBACK_LOOP_UNRESOLVED",
                "identifiable": False,
                "competing_explanations": [
                    f"{a}_initiated_cycle_propagating_to_{b}",
                    f"{b}_initiated_cycle_propagating_to_{a}",
                    "simultaneous_cycle_fault",
                ],
                "minimal_discriminating_requests": [
                    {"kind": "distributed_traces", "targets": [a, b], "goal": "resolve_cycle_onset_order"},
                    {"kind": "timeseries_metrics", "targets": [a, b], "goal": "compare_synchronized_onset_clock"},
                ],
                "latent_candidates": [],
            }

    # Check if all generic callers are explained by a single observed degraded root downstream.
    for s in deg:
        if s in healthy_services:
            continue
        callers = [c for c in generic if c != s and s in _reach(c)]
        if len(callers) >= 2 and len(callers) == len(generic) and set(scoped_typed) == {s}:
            return {
                "classification": "COMMON_DOWNSTREAM_ROOT",
                "identifiable": True,
                "root": s,
                "affected_callers": sorted(callers),
                "competing_explanations": [f"single_root_{s}_causing_{','.join(sorted(callers))}"],
                "minimal_discriminating_requests": [],
                "latent_candidates": [],
            }

    # Check for unobserved (or unavailable) shared downstream dependency across >=2 generic services.
    common_unobs: dict[str, set[str]] = {}
    for a, b in itertools.combinations(generic, 2):
        for dep in _reach(a) & _reach(b):
            if dep in healthy_services or dep in typed_local_faults:
                continue
            common_unobs.setdefault(dep, set()).update((a, b))
    if common_unobs:
        ordered = sorted(common_unobs.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        dep, hit = ordered[0]
        return {
            "classification": "UNOBSERVED_SHARED_DEPENDENCY",
            "identifiable": False,
            "shared_dependency": dep,
            "affected_callers": sorted(hit),
            "unavailable_witness": dep in unavail,
            "competing_explanations": [
                f"shared_dependency_failure:{dep}",
                f"independent_local_faults:{','.join(sorted(hit))}",
            ],
            "minimal_discriminating_requests": [
                {"kind": "service_health", "targets": [dep], "goal": "observe_shared_dependency_state"},
                {"kind": "application_logs", "targets": sorted(hit), "goal": "check_local_vs_remote_errors"},
            ],
            "latent_candidates": [dep],
        }

    # All degraded services have corroborated distinct typed local mechanisms -> independent!
    if len(scoped_typed) >= 2 and not generic:
        high_corr = [
            (a, b, r) for (a, b), r in sorted(res_corr.items())
            if a != b and a in scoped_typed and b in scoped_typed
            and isinstance(r, (int, float, np.integer, np.floating)) and not isinstance(r, bool)
            and math.isfinite(r) and 0.45 <= abs(r) <= 1.0
        ]
        if high_corr:
            return {
                "classification": "LATENT_COMMON_CAUSE_RESIDUAL_CORRELATED",
                "identifiable": False,
                "correlated_pairs": [{"a": a, "b": b, "residual_corr": r} for a, b, r in high_corr],
                "competing_explanations": [
                    "hidden_shared_infrastructure_confounder",
                    "independent_simultaneous_typed_faults",
                ],
                "minimal_discriminating_requests": [
                    {"kind": "service_dependencies", "targets": sorted({x for a, b, _ in high_corr for x in (a, b)}),
                     "goal": "discover_undeclared_shared_infra_edge"},
                ],
                "latent_candidates": sorted({x for a, b, _ in high_corr for x in (a, b)}),
            }
        return {
            "classification": "INDEPENDENT_SIMULTANEOUS_FAULTS",
            "identifiable": True,
            "roots": sorted(scoped_typed.items()),
            "competing_explanations": [f"independent_faults:{sorted(scoped_typed)}"],
            "minimal_discriminating_requests": [],
            "latent_candidates": [],
        }

    # Generic unlinked simultaneous failures -> undeclared latent common cause vs dual local faults.
    if len(generic) >= 2:
        return {
            "classification": "LATENT_COMMON_CAUSE_UNDECLARED",
            "identifiable": False,
            "affected_services": generic,
            "competing_explanations": [
                "undeclared_latent_shared_dependency_or_zone_outage",
                "independent_simultaneous_application_faults",
            ],
            "minimal_discriminating_requests": [
                {"kind": "application_logs", "targets": generic, "goal": "separate_local_exceptions_from_shared_timeout"},
                {"kind": "resource_queue_metrics", "targets": generic, "goal": "check_host_or_pool_saturation"},
                {"kind": "service_dependencies", "targets": generic, "goal": "verify_complete_infra_topology"},
            ],
            "latent_candidates": generic,
        }

    return {
        "classification": "INCIDENTAL_OR_INSUFFICIENT",
        "identifiable": False,
        "competing_explanations": ["insufficient_corroboration"],
        "minimal_discriminating_requests": [
            {"kind": "service_health", "targets": deg, "goal": "refresh_primary_observation"},
        ],
        "latent_candidates": [],
    }
