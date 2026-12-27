"""Strict developmental forward folds only. Do not score past the outer development cutoff."""

import argparse
import gzip
import json
import re
import sys
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.evaluation.window_witness import WindowWitness
from scripts.run_omega_xiii_full_bgl import counts, digest, incumbent

DEVELOPMENT_WINDOWS = 7247
DEVELOPMENT_DIGEST = "94239a6a5a57b4a869cdbf353413b7b906de8785324ffa1e4578489b0fe0294e"


def aggregate_prefix(stream, count=DEVELOPMENT_WINDOWS):
    """Decode only the first requested buckets from the pinned aggregate writer schema.

    Do not load the later outer cases or the trailing per-line-label dictionaries.
    One individual bucket is bounded; external JSON layouts are not supported.
    """
    decoder = json.JSONDecoder()
    size = 16 * 1024
    buf = stream.read(size)
    header = re.match(r'\s*\{\s*"schema"\s*:\s*1\s*,\s*"buckets"\s*:\s*\[', buf)
    if not header:
        raise ValueError("unrecognized aggregate writer format")
    buf = buf[header.end() :]
    rows = []
    while len(rows) < count:
        buf = buf.lstrip()
        if rows:
            while not buf:
                buf = stream.read(size).lstrip()
                if not buf:
                    raise ValueError("incomplete development prefix")
            if not buf.startswith(","):
                raise ValueError("missing development bucket separator")
            buf = buf[1:].lstrip()
        while True:
            try:
                row, end = decoder.raw_decode(buf)
                break
            except json.JSONDecodeError as err:
                if len(buf) > 8 * 1024**2:
                    raise ValueError("development bucket exceeds size limit") from err
                extra = stream.read(size)
                if not extra:
                    raise ValueError("incomplete development prefix") from err
                buf = (buf + extra).lstrip()
        if not isinstance(row, dict):
            raise TypeError("invalid development bucket")
        rows.append(row)
        buf = buf[end:]
    return rows


def choices(y, scores, base):
    order = np.argsort(-scores, kind="stable")
    s = scores[order]
    ends = np.r_[np.flatnonzero(s[:-1] != s[1:]), len(s) - 1]
    tp = np.cumsum(y[order])[ends]
    fp = ends + 1 - tp
    # Protect incumbent validation precision and FP budget simultaneously.
    precision = tp / (ends + 1)
    valid = (fp <= base["fp"]) & (precision >= base["precision"]) & (tp >= base["tp"])
    if not valid.any():
        return None
    pos = min(
        np.flatnonzero(valid),
        key=lambda i: (-int(tp[i]), int(fp[i]), -float(s[ends[i]])),
    )
    threshold = float(s[ends[pos]])
    return threshold, counts(y, scores >= threshold)


def error_structure(pred, ty, test, lexicon):
    groups = {}
    for cat, mask in [
        ("fn", (ty == 1) & ~pred),
        ("fp", (ty == 0) & pred),
        ("tp", (ty == 1) & pred),
        ("tn", (ty == 0) & ~pred),
    ]:
        group = [r for r, l in zip(test, mask) if l]
        groups[cat] = {
            "n": len(group),
            "at_least_one_unseen_signature": sum(
                any(t not in lexicon for t, _ in r["templates"]) for r in group
            ),
            "median_unique_observations": float(
                np.median([len(r["templates"]) for r in group])
            )
            if group
            else None,
            "over_twelve_unique_observations": sum(
                len(r["templates"]) > 12 for r in group
            ),
        }
    return groups


def evaluate(rows):
    if (
        len(rows) != DEVELOPMENT_WINDOWS
        or digest([r["id"] for r in rows]) != DEVELOPMENT_DIGEST
    ):
        raise ValueError("development cohort ID/count mismatch: refuse to score")
    for r in rows:
        r["top_templates"] = dict(r["templates"][:12])
    n = len(rows)
    fold_reports = []
    pooled = [[], [], []]

    def bags(g):
        return [tuple(t for t, _ in r["templates"]) for r in g]

    def truth(g):
        return np.asarray([int(r["label_is_anomaly"]) for r in g])

    for end in (0.8, 1.0):
        a, b, c = (round(n * (end - x)) for x in (0.4, 0.2, 0))
        train, val, test = rows[:a], rows[a:b], rows[b:c]
        name, report, (bv, bt) = incumbent(train, val, test)
        ref = report[name]
        vy = truth(val)
        model = WindowWitness.fit(bags(train), truth(train).tolist())
        mv = model.windows(bags(val))
        vballot = {
            "witness": mv,
            "equal_context": (bv + mv) / 2,
            "context_or_witness": 1 - (1 - bv) * (1 - mv),
            "context_and_witness": np.sqrt(np.maximum(0, bv * mv)),
        }
        selected = {
            "name": "incumbent",
            "threshold": ref["threshold"],
            "validation": ref["validation"],
        }
        candidates = [selected]
        for key, score in vballot.items():
            policy = choices(vy, score, ref["validation"])
            if policy:
                th, m = policy
                candidates.append({"name": key, "threshold": th, "validation": m})
        # Incumbent wins a tie; no model changes based on fold test outcomes.
        selected = max(
            candidates, key=lambda r: (r["validation"]["tp"], -r["validation"]["fp"])
        )
        mt = model.windows(bags(test))
        ty = truth(test)
        tballot = {
            "incumbent": bt,
            "witness": mt,
            "equal_context": (bt + mt) / 2,
            "context_or_witness": 1 - (1 - bt) * (1 - mt),
            "context_and_witness": np.sqrt(np.maximum(0, bt * mt)),
        }
        bp = bt >= ref["threshold"]
        ss = tballot[selected["name"]]
        wp = ss >= selected["threshold"]
        for dest, vals in zip(pooled, (ty, bp, wp)):
            dest.extend(vals)

        fold_reports.append(
            {
                "train": len(train),
                "val": len(val),
                "test": len(test),
                "test_id_sha256": digest([r["id"] for r in test]),
                "train_max": train[-1]["id"],
                "validation_max": val[-1]["id"],
                "test_min": test[0]["id"],
                "test_max": test[-1]["id"],
                "incumbent": {
                    "name": name,
                    "validation": ref["validation"],
                    "test": counts(ty, bp),
                    "ap": float(average_precision_score(ty, bt)),
                },
                "validation_policies_meeting_incumbent_bounds": candidates,
                "selected": selected,
                "witness_policy_test": counts(ty, wp),
                "witness_policy_ap": float(average_precision_score(ty, ss)),
                "raw_witness_ranking_ap": float(average_precision_score(ty, mt)),
                "incumbent_error_structure": error_structure(
                    bp, ty, test, model.lexicon
                ),
                "selected_error_structure": error_structure(
                    wp, ty, test, model.lexicon
                ),
            }
        )
    y, orig, candidate = map(np.asarray, pooled)
    return {
        "schema": "opsblaze/bgl-window-only-development-witness-v1",
        "split": "Only original 7,247 earliest development windows. Expanding 40% fit/20% tune/20% inner-test and 60% fit/20% tune/20% inner-test. Disjoint inner test cohorts. Original outer validation and final endpoint not scored.",
        "input_development_id_sha256": DEVELOPMENT_DIGEST,
        "supervision": "Window annotations only; no line labels. No node/timestamp identifiers enter classifiers. A positive window provides one latent witness; benign windows provide counterevidence; three deterministic refits.",
        "selection": "Incumbent or four fixed models. Validation constraints: no TP or precision loss and no FP increase; maximize TP then minimize FP, baseline wins exact ties.",
        "folds": fold_reports,
        "pooled_inner_test_windows": len(y),
        "pooled_incumbent": counts(y, orig),
        "pooled_policy": counts(y, candidate),
        "limits": "Development forensics only, not qualified for the known full-archive endpoint, original frozen XII cases or any external stream. Roots of errors are descriptive associations, not causal proof.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("development_json_gz", type=Path)
    a.add_argument("--output", type=Path, required=True)
    a.add_argument(
        "--from-aggregate",
        action="store_true",
        help="Decode only the fixed early window prefix from the original aggregate writer output",
    )
    o = a.parse_args()
    with gzip.open(o.development_json_gz, "rt") as f:
        rows = aggregate_prefix(f) if o.from_aggregate else json.load(f)
    result = evaluate(rows)
    o.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(
        result["pooled_incumbent"],
        result["pooled_policy"],
        [r["selected"]["name"] for r in result["folds"]],
    )
