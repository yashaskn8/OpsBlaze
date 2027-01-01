"""Prospective four-way Backblaze replay. No Q3 file is opened until both receipts exist."""

from __future__ import annotations

import hashlib
import json
import pickle
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import numpy as np
import pyarrow
import sklearn
from sklearn.metrics import average_precision_score

from scripts import genesis18_backblaze_alerts as alerts
from scripts import genesis18_backblaze_fit as fit
from scripts import genesis18_backblaze_hazard as hazard

DOC = Path("docs/engineering/genesis_xviii")


def write(name, obj):
    path = DOC / f"backblaze_{name}.json"
    path.parent.mkdir(exist_ok=True, parents=True)
    encoded = json.dumps(obj, sort_keys=True, allow_nan=False, indent=2) + "\n"
    if path.exists():
        prev = json.loads(path.read_text(encoding="utf-8"))

        def science(r):
            return {
                k: v
                for k, v in r.items()
                if not k.endswith(("_utc", "_wall_s", "_cpu_s", "_rss_mib"))
            }

        if science(prev) != science(json.loads(encoded)):
            raise ValueError(f"refusing to overwrite different {name} receipt")
    else:
        with path.open("x", encoding="utf-8", newline="\n") as f:
            f.write(encoded)
    return fit.sha(path)


def fingerprint(models):
    # Fingerprint the actual fitted objects. Never load a serialized model.
    return hashlib.sha256(pickle.dumps(models, protocol=5)).hexdigest()


def now():
    return datetime.now(UTC).isoformat()


def remember(d):
    return set(d["serials"]), set(d["models"])


def develop(bundle):
    started = perf_counter()
    hazard.augment(bundle)
    tr = bundle.pop("data")
    prior = {"train": remember(tr)}
    custody = {"train": tr["receipt"]}
    del tr
    dev = fit.load("dev")
    prior["dev"] = remember(dev)
    custody["dev"] = dev["receipt"]
    pop = fit.cohort(dev, 3)
    p = hazard.predict(
        dev, bundle["models"][3], bundle["profiles"], pop, development=True
    )
    valid = pop["target"] >= 0
    ap = {
        k: float(average_precision_score(pop["target"][valid], v[valid]))
        for k, v in p.items()
    }
    primary = max(("damage", "trajectories"), key=ap.get)
    print("Q1 March 3d AP", ap, "primary", primary, flush=True)
    models = bundle["models"]
    receipt = {
        "protocol": "Backblaze-XVIII-v1",
        "frozen_utc": now(),
        "sources": custody.copy(),
        "versions": [sklearn.__version__, np.__version__, pyarrow.__version__],
        "model_sha256": fingerprint((models, bundle["profiles"])),
        "model_code": {
            Path(p).name: fit.sha(Path(p)) for p in (fit.__file__, hazard.__file__)
        },
        "horizons": {
            h: {
                "fitted_sha256": fingerprint(m),
                "train_prevalence": m["prevalence"],
                "positives": m["positives"],
                "sample_rows": m["sampled_rows"],
                "boost_rounds": int(m["gb"].n_iter_),
            }
            for h, m in models.items()
        },
        "development_3d_ap": ap,
        "selected_candidate": primary,
        "profiles": len(bundle["profiles"]),
        "training_wall_s": bundle["elapsed"],
        "development_wall_s": perf_counter() - started,
    }
    return {
        "bundle": bundle,
        "prior": prior,
        "primary": primary,
        "model": receipt,
        "model_receipt": write("models", receipt),
    }


def calibrate(state):
    started = perf_counter()
    bundle = state["bundle"]
    verify_models(state)
    cal = fit.load("cal")
    state["prior"]["cal"] = remember(cal)
    cuts = {}
    for h, m in bundle["models"].items():
        pop = fit.cohort(cal, h)
        y = pop["target"]
        predictions = hazard.predict(cal, m, bundle["profiles"], pop)
        cuts[str(h)] = {key: alerts.calibrate(y, p) for key, p in predictions.items()}
        print(
            "Q2 calibration",
            h,
            "elapsed",
            round(perf_counter() - started, 1),
            flush=True,
        )
        del predictions
    freeze = {
        "frozen_utc": now(),
        "model_receipt_sha256": state["model_receipt"],
        "source": cal["receipt"],
        "policy": "strict_gt_Q2_negative_cutoff",
        "evaluation_code": {
            Path(p).name: fit.sha(Path(p)) for p in (alerts.__file__, __file__)
        },
        "thresholds": cuts,
        "calibration_wall_s": perf_counter() - started,
    }
    state["threshold_receipt"] = write("thresholds", freeze)
    print("FROZEN", state["threshold_receipt"], flush=True)


def verify_models(state):
    path = DOC / "backblaze_models.json"
    bundle = state["bundle"]
    if fit.sha(path) != state["model_receipt"]:
        raise ValueError("altered model receipt")
    prior = json.loads(path.read_text(encoding="utf-8"))
    if (
        prior["model_sha256"] != fingerprint((bundle["models"], bundle["profiles"]))
        or prior["selected_candidate"] != state["primary"]
    ):
        raise ValueError("model changed after fitting")
    for p in (fit.__file__, hazard.__file__):
        if prior["model_code"][Path(p).name] != fit.sha(Path(p)):
            raise ValueError("model code changed")


def frozen_policy(state):
    verify_models(state)
    file = DOC / "backblaze_thresholds.json"
    if fit.sha(file) != state["threshold_receipt"]:
        raise ValueError("thresholds changed")
    receipt = json.loads(file.read_text(encoding="utf-8"))
    if receipt["model_receipt_sha256"] != state["model_receipt"]:
        raise ValueError("thresholds bound to a different fit")
    for p in (alerts.__file__, __file__):
        if receipt["evaluation_code"][Path(p).name] != fit.sha(Path(p)):
            raise ValueError("protocol changed")
    return receipt["thresholds"]


def qualify(state):
    thresholds = frozen_policy(state)
    started = perf_counter()
    out = {
        "opened_utc": now(),
        "classification": "EXPOSED_REGRESSION_ONLY",
        "promotion_eligible": False,
        "selected_candidate": state["primary"],
        "threshold_receipt_sha256": state["threshold_receipt"],
        "model_receipt_sha256": state["model_receipt"],
        "horizons": {},
    }
    d = fit.load("final")
    prior = state["prior"]
    serials, models = remember(d)
    out["source"] = d["receipt"]
    out["overlap"] = {
        k: {"serials": len(serials & s), "models": len(models & m)}
        for k, (s, m) in prior.items()
    }
    seen = set.union(*(v[0] for v in prior.values()))
    known = set.union(*(v[1] for v in prior.values()))
    out["new_devices"] = len(serials - seen)
    out["new_models"] = len(models - known)
    out["model_changes"] = len(fit._index(d)[1]) - len(serials)
    out["gaps"] = int(((np.diff(d["sn"]) == 0) & (np.diff(d["day"]) > 1)).sum())
    out["late_entries"] = int((d["day"][fit._index(d)[1]] > 0).sum())
    out["early_exits_no_failure"] = int(
        (
            (d["day"] < d["days"] - 1)
            & (d["failure"] == 0)
            & np.r_[np.diff(d["sn"]) != 0, True]
        ).sum()
    )
    groups = {
        "all": np.ones(len(d["sn"]), bool),
        "device_disjoint": np.array([s not in seen for s in d["serials"]])[d["sn"]],
        "model_disjoint": np.array([m not in known for m in d["models"]])[d["model"]],
    }
    bundle = state["bundle"]
    for h, model in bundle["models"].items():
        pop = fit.cohort(d, h)
        scores = hazard.predict(d, model, bundle["profiles"], pop)
        results = {
            "administrative_right_censor": pop["right"],
            "first_failures": len(pop["events"]),
        }
        for group, keep in groups.items():
            reports, hits = {}, {}
            for name, p in scores.items():
                params = thresholds[str(h)][name]
                reports[name], hits[name] = alerts.evaluate(
                    d, pop, p, params, h, model["prevalence"], keep
                )
                if name in (state["primary"], "growth", "logistic", "hgb"):
                    key = name + "_persist"
                    reports[key], hits[key] = alerts.evaluate(
                        d, pop, p, params, h, model["prevalence"], keep, persist=True
                    )
            results[group] = {
                "methods": reports,
                "paired": alerts.compare(hits, state["primary"]),
            }
        out["horizons"][str(h)] = results
        print("Q3 scored", h, round(perf_counter() - started, 1), flush=True)
        del scores
    out["evaluation_wall_s"] = perf_counter() - started
    print("Final receipt", write("final", out), flush=True)


def main():
    state = develop(fit.train())
    calibrate(state)
    qualify(state)


if __name__ == "__main__":
    main()
