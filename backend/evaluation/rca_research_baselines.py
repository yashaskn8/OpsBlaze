"""Local research baseline reproductions for controlled RCA comparative evaluation.

Implements faithful, self-contained, zero-extra-dependency reproductions of key
published RCA baselines over identical evaluation inputs (clearly labeled as
local reproductions, never claiming upstream paper numbers as our measurements):
1. BARO-repro (robust median/IQR standardized post-onset shift, Pham et al., FSE 2024)
2. MicroRCA-repro (attributed call-graph Personalized PageRank propagation, Wu et al., NOMS 2020)
3. CIRCA-repro (dependency-conditioned linear regression residual intervention test, Li et al., KDD 2022)
4. MicroRank-repro (trace spectrum Ochiai fault localization over failing vs passing paths, Yu et al., WWW 2021)
5. TORAI-repro (graph-independent multi-modal severity clustering + intra-cluster precedence, FSE 2026)
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from backend.evaluation.multimodal_rca import _indicator_service


def _robust_z_max(pre: list[float], post: list[float]) -> float:
    """BARO-style robust post-onset shift using pre-onset median, IQR/MAD, and relative floor."""
    n_pre = len(pre)
    n_post = len(post)
    if n_pre < 3 or n_post < 1:
        return 0.0
    s_pre = sorted(pre)
    mid = n_pre // 2
    med = float(s_pre[mid]) if (n_pre & 1) else 0.5 * (s_pre[mid - 1] + s_pre[mid])
    q25 = s_pre[int(0.25 * (n_pre - 1))]
    q75 = s_pre[int(0.75 * (n_pre - 1))]
    iqr = (q75 - q25) / 1.349
    devs_pre = sorted(abs(v - med) for v in pre)
    mad = 1.4826 * (float(devs_pre[mid]) if (n_pre & 1) else 0.5 * (devs_pre[mid - 1] + devs_pre[mid]))
    # Relative floor prevents near-zero constant series noise from exploding z-scores
    base_mag = max(abs(med), abs(q75), abs(q25), 1e-3)
    scale = max(iqr, mad, 0.05 * base_mag, 1e-3)
    s_post = sorted(post)
    mid_p = n_post // 2
    med_post = float(s_post[mid_p]) if (n_post & 1) else 0.5 * (s_post[mid_p - 1] + s_post[mid_p])
    q85_dev = sorted(abs(v - med) for v in post)[int(0.85 * (n_post - 1))]
    return (0.65 * abs(med_post - med) + 0.35 * q85_dev) / scale


def baro_repro(
    candidates: list[str],
    series_by_column: dict[str, tuple[list[float], list[float]]],
) -> list[str]:
    """BARO-style robust median/IQR standardized deviation ranking (metrics-only)."""
    best: dict[str, float] = {s: 0.0 for s in candidates}
    for col, (pre, post) in series_by_column.items():
        svc = _indicator_service(col, candidates)
        if svc not in best:
            continue
        z = _robust_z_max(pre, post)
        if z > best[svc]:
            best[svc] = z
    return sorted(candidates, key=lambda s: (-best[s], s))


def microrca_repro(
    candidates: list[str],
    series_by_column: dict[str, tuple[list[float], list[float]]],
    edges: list[list[str]],
    *,
    damping: float = 0.85,
    iterations: int = 25,
) -> list[str]:
    """MicroRCA-style Personalized PageRank over reversed call graph weighted by anomaly score."""
    node_anom: dict[str, float] = {s: 0.0 for s in candidates}
    for col, (pre, post) in series_by_column.items():
        svc = _indicator_service(col, candidates)
        if svc in node_anom:
            node_anom[svc] = max(node_anom[svc], math.log1p(_robust_z_max(pre, post)))

    cand_set = set(candidates)
    # Random walk moves from caller -> callee (following dependency direction toward root cause)
    out_edges: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        if len(e) == 2 and e[0] in cand_set and e[1] in cand_set and e[0] != e[1]:
            out_edges[e[0]].append(e[1])

    tot_anom = sum(node_anom.values())
    pers = {s: (node_anom[s] / tot_anom if tot_anom > 0 else 1.0 / max(1, len(candidates))) for s in candidates}
    rank = dict(pers)
    for _ in range(iterations):
        nxt = {s: (1.0 - damping) * pers[s] for s in candidates}
        for u in candidates:
            nbrs = out_edges.get(u)
            if not nbrs:
                nxt[u] += damping * rank[u]
                continue
            w_sum = sum(max(0.05, node_anom[v]) for v in nbrs)
            for v in nbrs:
                nxt[v] += damping * rank[u] * (max(0.05, node_anom[v]) / w_sum)
        rank = nxt
    return sorted(candidates, key=lambda s: (-rank[s], -node_anom[s], s))


def circa_repro(
    candidates: list[str],
    series_by_column: dict[str, tuple[list[float], list[float]]],
    edges: list[list[str]],
) -> list[str]:
    """CIRCA-style regression-residual intervention test conditioned on callees (parents in causal DAG).

    In a microservice call graph, a caller's metric depends on its callees' metrics.
    For each service s, regress s's post-onset metric shift on its callees' shifts
    using pre-onset covariance; services with the largest unexplained residual
    represent direct structural interventions (root causes).
    """
    # Pick representative highest-shift series per service
    svc_series: dict[str, tuple[list[float], list[float], float]] = {}
    for col, (pre, post) in series_by_column.items():
        svc = _indicator_service(col, candidates)
        if svc not in candidates or len(pre) < 5 or len(post) < 5:
            continue
        z = _robust_z_max(pre, post)
        prev = svc_series.get(svc)
        if prev is None or z > prev[2]:
            svc_series[svc] = (pre, post, z)

    cand_set = set(candidates)
    callees: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        if len(e) == 2 and e[0] in cand_set and e[1] in cand_set and e[0] != e[1]:
            callees[e[0]].append(e[1])

    residual_scores: dict[str, float] = {s: 0.0 for s in candidates}
    for svc in candidates:
        if svc not in svc_series:
            continue
        pre_y, post_y, raw_z = svc_series[svc]
        deps = [d for d in callees.get(svc, ()) if d in svc_series]
        if not deps:
            residual_scores[svc] = raw_z
            continue
        # Condition on the single most-correlated callee (simple bounded OLS on pre-onset window)
        best_resid_z = raw_z
        for d in deps:
            pre_x, post_x, _ = svc_series[d]
            n = min(len(pre_y), len(pre_x))
            m = min(len(post_y), len(post_x))
            if n < 5 or m < 3:
                continue
            mx = sum(pre_x[:n]) / n
            my = sum(pre_y[:n]) / n
            var_x = sum((pre_x[i] - mx) ** 2 for i in range(n))
            if var_x <= 1e-9:
                continue
            cov_xy = sum((pre_x[i] - mx) * (pre_y[i] - my) for i in range(n))
            beta = cov_xy / var_x
            alpha = my - beta * mx
            pre_res = [pre_y[i] - (alpha + beta * pre_x[i]) for i in range(n)]
            post_res = [post_y[i] - (alpha + beta * post_x[i]) for i in range(m)]
            rz = _robust_z_max(pre_res, post_res)
            # Only discount if callee explains variance well
            if rz < best_resid_z:
                best_resid_z = rz
        # Blend raw and conditioned residual smoothly so poorly-correlated edges don't zero out real faults
        residual_scores[svc] = 0.75 * best_resid_z + 0.25 * raw_z
    return sorted(candidates, key=lambda s: (-residual_scores[s], s))


def microrank_repro(
    candidates: list[str],
    trace_v2: dict[str, Any] | None,
) -> list[str]:
    """MicroRank-style spectrum (Ochiai) fault localization using span error/latency statistics."""
    stats = (trace_v2 or {}).get("service_stats") or {}
    scores: dict[str, float] = {s: 0.0 for s in candidates}
    total_ef = sum(max(0, int(stats.get(s, {}).get("post_errors") or 0)) for s in candidates)
    for s in candidates:
        st = stats.get(s) or {}
        ef = max(0, int(st.get("post_errors") or 0))
        post_s = max(1, int(st.get("post_spans") or 0))
        ep = max(0, post_s - ef)
        ochiai = (ef / math.sqrt(max(1, total_ef * (ef + ep)))) if (ef > 0 and total_ef > 0) else 0.0
        # Add latency spectrum fallback when statusCode is null
        pre_p90 = float(st.get("pre_p90_us") or 0.0)
        post_p90 = float(st.get("post_p90_us") or 0.0)
        lat_spec = math.log1p(max(0.0, (post_p90 / pre_p90) - 1.0)) if pre_p90 > 0 else 0.0
        scores[s] = 3.0 * ochiai + 0.35 * lat_spec
    return sorted(candidates, key=lambda s: (-scores[s], s))


def torai_repro(
    candidates: list[str],
    series_by_column: dict[str, tuple[list[float], list[float]]],
    log_v2: dict[str, dict[str, Any]] | None,
    trace_v2: dict[str, Any] | None,
) -> list[str]:
    """TORAI-style graph-independent multi-source severity clustering + intra-cluster ranking."""
    # Step 1: Per-service multi-source anomaly severity (zero call-graph edges used!)
    m_z: dict[str, float] = {s: 0.0 for s in candidates}
    for col, (pre, post) in series_by_column.items():
        svc = _indicator_service(col, candidates)
        if svc in m_z:
            m_z[svc] = max(m_z[svc], math.log1p(_robust_z_max(pre, post)))

    l_z: dict[str, float] = {s: 0.0 for s in candidates}
    for s, ls in (log_v2 or {}).items():
        if s in l_z:
            l_z[s] = math.log1p(
                float(ls.get("novel_err_idf_score") or 0.0)
                + 0.8 * float(ls.get("novel_behav_idf_score") or 0.0)
                + 0.5 * float(ls.get("err_template_surge_idf_score") or 0.0)
            )

    t_z: dict[str, float] = {s: 0.0 for s in candidates}
    for s, st in ((trace_v2 or {}).get("service_stats") or {}).items():
        if s in t_z:
            t_z[s] = math.log1p(
                float(st.get("novel_ops_idf_score") or 0.0)
                + float(st.get("local_leaf_post_errors") or 0.0)
                + max(0.0, float(st.get("max_op_self_lat_ratio") or 1.0) - 1.0)
            )

    # Normalize each modality by its max across candidates (severity normalization)
    m_max = max(m_z.values(), default=1.0) or 1.0
    l_max = max(l_z.values(), default=1.0) or 1.0
    t_max = max(t_z.values(), default=1.0) or 1.0

    # Severity-based clustering (2 clusters: high-severity top cluster vs background)
    sev = {
        s: (m_z[s] / m_max) + (l_z[s] / l_max if l_max > 0.1 else 0.0) + (t_z[s] / t_max if t_max > 0.1 else 0.0)
        for s in candidates
    }
    return sorted(candidates, key=lambda s: (-sev[s], -l_z[s], -m_z[s], s))


def rcd_repro(
    candidates: list[str],
    series_by_column: dict[str, tuple[list[float], list[float]]],
) -> list[str]:
    """RCD-style (Ikram et al., NeurIPS 2022) hierarchical interventional distribution-shift ranking.

    Estimates marginal pre-vs-post distribution shift per entity while penalizing entities whose
    shift is statistically collinear with a larger fleet-wide shift (approximate Psi-PC local intervention).
    """
    svc_raw: dict[str, float] = {s: 0.0 for s in candidates}
    kpi_groups: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for col, (pre, post) in series_by_column.items():
        svc = _indicator_service(col, candidates)
        if svc not in svc_raw:
            continue
        z = _robust_z_max(pre, post)
        suffix = col[len(svc) + 1:] if col.startswith(f"{svc}_") else col
        kpi_fam = suffix.rsplit("_", 1)[0] if (suffix.rsplit("_", 1)[-1].isdigit() and "_" in suffix) else suffix
        kpi_groups[kpi_fam].append((svc, z))

    for _fam, entries in kpi_groups.items():
        if len(entries) >= 3:
            zs = sorted(z for _, z in entries)
            med = zs[len(zs) // 2]
            for svc, z in entries:
                adj = max(0.0, z - med)
                if adj > svc_raw[svc]:
                    svc_raw[svc] = adj
        else:
            for svc, z in entries:
                if z > svc_raw[svc]:
                    svc_raw[svc] = z
    return sorted(candidates, key=lambda s: (-svc_raw[s], s))


def tracerca_repro(
    candidates: list[str],
    trace_v2: dict[str, Any] | None,
) -> list[str]:
    """TraceRCA-style (Li et al., IWQoS 2021) anomalous-trace frequent-itemset & self-time localization."""
    stats = (trace_v2 or {}).get("service_stats") or {}
    scores: dict[str, float] = {s: 0.0 for s in candidates}
    for s in candidates:
        st = stats.get(s) or {}
        leaf_err = float(st.get("local_leaf_post_errors") or 0.0)
        tot_err = float(st.get("post_errors") or 0.0)
        pre_st = float(st.get("pre_self_p90_us") or 0.0)
        post_st = float(st.get("post_self_p90_us") or 0.0)
        self_ratio = (post_st / pre_st) if pre_st > 0 else 1.0
        scores[s] = 2.5 * math.log1p(leaf_err) + 0.8 * math.log1p(tot_err) + 1.5 * math.log1p(max(0.0, self_ratio - 1.0))
    return sorted(candidates, key=lambda s: (-scores[s], s))


def pdiagnose_repro(
    candidates: list[str],
    series_by_column: dict[str, tuple[list[float], list[float]]],
    log_v2: dict[str, dict[str, Any]] | None,
    trace_v2: dict[str, Any] | None,
) -> list[str]:
    """PDiagnose-style (Hou et al., IWQoS 2021) lightweight multimodal voting across metrics, logs, and traces."""
    votes: dict[str, float] = {s: 0.0 for s in candidates}
    m_scores = {s: 0.0 for s in candidates}
    for col, (pre, post) in series_by_column.items():
        svc = _indicator_service(col, candidates)
        if svc in m_scores:
            m_scores[svc] = max(m_scores[svc], _robust_z_max(pre, post))
    for s, sc in m_scores.items():
        if sc >= 3.5:
            votes[s] += 1.0 + 0.1 * math.log1p(sc)
    for s, ls in (log_v2 or {}).items():
        if s in votes and (ls.get("anomalous_error_surge") or float(ls.get("novel_err_idf_score") or 0.0) > 0.5):
            votes[s] += 1.0 + 0.1 * math.log1p(float(ls.get("novel_err_idf_score") or 0.0))
    for s, st in ((trace_v2 or {}).get("service_stats") or {}).items():
        if s in votes:
            pre_p = float(st.get("pre_self_p90_us") or 0.0)
            post_p = float(st.get("post_self_p90_us") or 0.0)
            if int(st.get("local_leaf_post_errors") or 0) >= 2 or (pre_p > 0 and post_p >= 2.0 * pre_p):
                votes[s] += 1.0
    return sorted(candidates, key=lambda s: (-votes[s], -m_scores[s], s))
