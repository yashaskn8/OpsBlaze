"""Aggregate SMART heterogeneity across models on the January training cohort only."""

import json

import numpy as np

from scripts import genesis18_backblaze_fit as fit
from scripts.genesis18_backblaze_prospective import DOC, write


def by_model(models, raw):
    """Model ranges use one snapshot per serial so long-lived drives get no extra weight."""
    ids, counts = np.unique(models, return_counts=True)
    groups = [raw[models == m] for m in ids[counts >= 100]]
    if not groups:
        raise ValueError("no models with sufficient observations")
    attributes = {}
    for j, name in enumerate(fit.SMART_COLS):
        missing = [float((g[:, j] < 0).mean()) for g in groups]
        observed = [g[g[:, j] >= 0, j] for g in groups]
        medians = [float(np.median(values)) for values in observed if len(values)]
        high = [float(np.quantile(values, 0.99)) for values in observed if len(values)]
        attributes[name] = {
            "models_observed": len(medians),
            "missing_min_max": [min(missing), max(missing)],
            "median_min_max": [min(medians), max(medians)] if medians else None,
            "p99_min_max": [min(high), max(high)] if high else None,
        }
    return {
        "models": len(groups),
        "devices": sum(map(len, groups)),
        "attributes": attributes,
    }


def main():
    train = fit.load("train")
    receipt = json.loads((DOC / "backblaze_models.json").read_text(encoding="utf-8"))
    source = train["receipt"]["parquet_sha256"]
    if receipt["sources"]["train"]["parquet_sha256"] != source:
        raise ValueError("training cohort changed")
    first = np.flatnonzero(np.r_[True, np.diff(train["sn"]) != 0])
    report = by_model(train["model"][first], train["raw"][first])
    report["snapshot"] = (
        "First January observation per serial, at least 100 serials per model."
    )
    report["source_sha256"] = source
    report["classification"] = "EXPOSED_REGRESSION_ONLY"
    print(write("smart_audit", report))


if __name__ == "__main__":
    main()
