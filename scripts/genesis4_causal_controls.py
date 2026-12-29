"""Metric-only adapters to the unmodified OpsBlaze default and v4 rankers."""

import numpy as np

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.telemetry_benchmark import MAX_SAMPLES
from scripts.genesis4_causal import Localization, validate


def localize_control(fit, calibration, observed, graphs, *, version="default") -> Localization:
    """Return native ranking and its accepted leader; these controls name one leader."""
    validate(fit, calibration, observed, graphs)
    if version not in ("default", "v4"):
        raise ValueError("unknown control version")
    cfg = CausalEngineConfig() if version == "default" else CausalEngineConfig.omega_xi_v4()
    d = fit.shape[1]
    # Both historical sources precede the observation. Preserve the native
    # per-channel sample cap using the most recent available reference rows.
    pre = np.concatenate((fit, calibration.reshape(-1, d)))[-(MAX_SAMPLES-len(observed)):]
    names = [f"channel{i:02}" for i in range(d)]
    series = {n: (pre[:, i].tolist(), observed[:, i].tolist()) for i, n in enumerate(names)}
    out = rank_causal_case(candidates=names, series_by_column=series, config=cfg)
    ranking = tuple(names.index(name) for name in out["ranking"])
    selected = () if out["abstain"] else ranking[:1]
    return Localization(selected, (), ranking, (selected,), (), (), False)
