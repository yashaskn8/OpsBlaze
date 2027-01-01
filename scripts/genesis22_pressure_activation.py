"""Offline matched-reference pressure activation and independent corroboration.

Inputs are already source-bound, calibrated telemetry and observed incidence.
The outputs describe controlled pressure hypotheses, not a production incident
decision, calibrated harm probability or authorization.
"""

from __future__ import annotations

import numpy as np

# Typed contract matches the Hotel cgroup 20-channel sequence. No names in score.
GROUPS = ((0, 1, 2), (4, 5, 6, 7, 8), (9, 10, 11, 12), (13, 14, 15, 16), (3, 18, 19))
WORK_COST = (3, 8, 9, 10, 16, 18, 19)
N_CHANNELS = 20


def pair_arrays(ref, current, n):
    a, b = np.asarray(ref, dtype=float), np.asarray(current, dtype=float)
    if (
        a.ndim != 3
        or b.ndim != 3
        or a.shape[:2] != b.shape[:2]
        or a.shape[1] != n
        or a.shape[-1] != 5
        or b.shape[-1] != 6
        or not 2 <= a.shape[0] <= 128
    ):
        raise ValueError("fixed 5/6 matched calibration windows required")
    if not np.isfinite(a).all() or not np.isfinite(b).all():
        return None
    return a, b


def peer_residual(z):
    """Compare every row against only other contemporaneous rows."""
    out = np.empty_like(z)
    for i in range(len(z)):
        center = np.median(np.delete(z, i, axis=0), axis=0)
        out[i] = z[i] - np.maximum(center, 0.0)
    return out


def node_pressure(ref, current):
    p = pair_arrays(ref, current, 2)
    if p is None:
        return None
    a, b = p
    if np.any((a < 0) | (a > 100)) or np.any((b < 0) | (b > 100)):
        raise ValueError("node utilization must be percentage units")
    center = np.median(a, axis=-1)
    scale = np.maximum(
        np.maximum(1.0, 0.03 * np.abs(center)),
        1.4826 * np.median(np.abs(a - center[:, :, None]), axis=-1),
    )
    raw = (np.median(b, axis=-1) - center) / scale
    specific = peer_residual(raw)
    # Positive raw change is mandatory too; a falling gauge never becomes
    # pressure by comparison with a faster-falling peer.
    points = np.maximum(0, np.minimum(raw, specific)).max(axis=1)
    return points


def service_pressure(ref, current):
    p = pair_arrays(ref, current, N_CHANNELS)
    if p is None:
        return None
    a, b = p
    if np.any(a < 0) or np.any(b < 0) or np.any(a > 1e100) or np.any(b > 1e100):
        raise ValueError("outside declared nonnegative counter profile")
    refmid = np.median(a, axis=-1)
    curmid = np.median(b, axis=-1)
    floor = np.maximum(0.03 * np.median(refmid, axis=0), 1e-8)
    unit = np.maximum(refmid, floor)
    raw = np.arcsinh(curmid / unit) - np.arcsinh(refmid / unit)
    raw[:, list(WORK_COST)] -= raw[:, [17]]
    raw[:, 0] *= -1  # IPC loss is pressure, not IPC gain.
    # The groups share hardware mechanisms; no independence multiplication.
    positive = np.maximum(0, np.minimum(raw, peer_residual(raw)))
    group = np.stack([np.max(positive[:, list(g)], axis=1) for g in GROUPS], axis=1)
    # Sum two strongest distinct mechanisms, not twenty correlated counters.
    return np.sort(group, axis=1)[:, -2:].sum(axis=1)


def fit_limits(calibration):
    host = []
    service = []
    for nr, nc, sr, sc in calibration:
        h = node_pressure(nr, nc)
        s = service_pressure(sr, sc)
        if h is None or s is None:
            raise ValueError("healthy calibration incomplete")
        host.append(float(h.max()))
        service.append(float(s.max()))
    if len(host) < 8:
        raise ValueError("need at least eight independent healthy calibration blocks")
    return {
        "node_cut": max(1.0, max(host)),
        "service_cut": max(0.25, max(service)),
        "calibration_n": len(host),
    }


def assess(
    node_ref,
    node_current,
    cgroup_ref,
    cgroup_current,
    placement,
    limits,
    *,
    reference_verified=True,
):
    """Separate node-only point and stricter jointly corroborated hypothesis.

    A false alarm flag is only threshold non-exceedance in this experiment.
    It is not proof of healthy operation, because unmeasured causes can coexist.
    """
    unavailable = {
        "node_active": None,
        "joint_active": None,
        "node_set": None,
        "joint_set": None,
        "host": None,
    }
    if not reference_verified:
        return unavailable.copy()
    h = node_pressure(node_ref, node_current)
    if h is None:
        return unavailable.copy()
    hcut = float(limits["node_cut"])
    scut = float(limits["service_cut"])
    if not np.isfinite(hcut) or not np.isfinite(scut) or hcut < 1.0 or scut < 0.25:
        raise ValueError("invalid healthy calibration limits")
    active = bool(h.max() > hcut)
    winners = np.flatnonzero(np.abs(h - h.max()) <= 1e-10)
    chosen = int(winners[0]) if active and len(winners) == 1 else None
    result = {
        **unavailable,
        "node_active": active,
        "node_set": () if not active else None,
        "host": chosen,
        "node_scores": h,
    }
    if not active:
        result.update(joint_active=False, joint_set=())
        return result
    if chosen is None or placement is None:
        return result
    m = np.asarray(placement)
    if (
        m.ndim != 2
        or m.dtype.kind not in "biu"
        or m.shape[1] != len(h)
        or np.any((m != 0) & (m != 1))
        or not m.any(axis=1).all()
    ):
        raise ValueError("explicit complete observed incidence required")
    members = tuple(np.flatnonzero(m[:, chosen]))
    result["node_set"] = members
    s = service_pressure(cgroup_ref, cgroup_current)
    if s is None:
        return result
    if len(s) != len(m):
        raise ValueError("incidence row mismatch")
    corroborated = bool(members) and bool(s[list(members)].max() > scut)
    result.update(
        service_scores=s,
        joint_active=corroborated,
        joint_set=members if corroborated else (),
    )
    return result
