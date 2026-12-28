"""Custodian grades frozen opaque RCA rankings against required/optional service labels."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import numpy as np


def _matching(chosen, accepted):
    """One predicted service can cover at most one required service."""
    assignment = {}

    def extend(key, seen):
        for service in sorted(accepted[key] & chosen):
            if service not in seen:
                seen.add(service)
                if service not in assignment or extend(assignment[service], seen):
                    assignment[service] = key
                    return True
        return False

    for key in accepted:
        extend(key, set())
    return len(assignment)


def _micro(rows, pos, fp, fn):
    a, b, c = (sum(r[k] for r in rows) for k in [pos, fp, fn])
    return {
        "tp": a,
        "fp": b,
        "fn": c,
        "precision": a / (a + b) if a + b else None,
        "recall": a / (a + c) if a + c else None,
        "f1": 2 * a / (2 * a + b + c) if 2 * a + b + c else None,
    }


def grade(pred_path, key_path, pin):
    raw = pred_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError("prediction lock mismatch")
    records = [json.loads(line) for line in raw.splitlines()]
    truth = json.loads(key_path.read_text())
    targets = {r["case_id"]: r for r in truth}
    if (
        len(targets) != len(truth)
        or len(records) != len(targets)
        or {r["case_id"] for r in records} != set(targets)
    ):
        raise ValueError("missing or repeated cases")
    if not records:
        raise ValueError("empty RCA cohort")
    names = set(records[0]["methods"])
    if not names:
        raise ValueError("empty method roster")
    scored = defaultdict(list)
    grouped = defaultdict(list)
    for r in records:
        key = targets[r["case_id"]]
        roster = set(r["candidate_roster"])
        if len(roster) != len(r["candidate_roster"]) or set(r["methods"]) != names:
            raise ValueError("candidate or method mismatch")
        accepted = defaultdict(set)
        optional = set()
        for f in key["faults"]:
            aliases = {f["service"], *f["also_accept"]}
            if f["role"] == "required":
                accepted[f["service"]].update(aliases)
            elif f["role"] == "optional":
                optional.update(aliases)
            elif f["role"] != "not_effective":
                raise ValueError("unexpected fault role")
        if not accepted:
            raise ValueError("no effective required root")
        wanted = set.union(*accepted.values())
        edges = {tuple(e) for e in key["edges"]}
        nodes = {a for e in edges for a in e}
        for name, m in r["methods"].items():
            rank = m["ranking"]
            if len(set(rank)) != len(rank) or set(rank) != roster:
                raise ValueError("unmatched forced ranking")
            hits = [i + 1 for i, s in enumerate(rank) if s in wanted]
            out = {
                "case": r["case_id"],
                "system": key["group"],
                "candidate_hits": _matching(roster, accepted),
                "required": len(accepted),
                "multiple": len(accepted) > 1,
                "top1": int(bool(hits) and hits[0] == 1),
                "top3": int(any(i <= 3 for i in hits)),
                "top5": int(any(i <= 5 for i in hits)),
                "rr": 1 / hits[0] if hits else 0.0,
                "answered": not m["abstain"]
                if isinstance(m["abstain"], bool)
                else None,
                "confidence": m.get("confidence"),
                "cpu": m["cpu_s"],
            }
            if "roots" in m:
                roots = set(m["roots"])
                if not roots <= roster:
                    raise ValueError("root outside candidate roster")
                matches = _matching(roots, accepted)
                # Optional-only calls are ignored; duplicate guesses for one required cause do not earn extra true positives.
                size = len(roots - (optional - wanted))
                out.update(
                    root_tp=matches,
                    root_fp=size - matches,
                    root_fn=len(accepted) - matches,
                )
            if "plausible_edges" in m and key["process_applicable"]:
                dp = {tuple(v) for v in m["plausible_edges"]}
                dn = set(m["plausible_nodes"])
                if not dn <= roster or not {x for e in dp for x in e} <= roster:
                    raise ValueError("propagation outside roster")
                out.update(
                    edge_tp=len(dp & edges),
                    edge_fp=len(dp - edges),
                    edge_fn=len(edges - dp),
                    node_tp=len(nodes & dn),
                    node_fp=len(dn - nodes),
                    node_fn=len(nodes - dn),
                )
            scored[name].append(out)
        grouped[key["group"]].append(r["case_id"])

    def summ(rows):
        ans = [r for r in rows if r["answered"] is True]
        subset = [r for r in rows if "edge_tp" in r]
        multi = [r for r in rows if r["multiple"] and "root_tp" in r]
        return {
            "n": len(rows),
            "top1_count": sum(r["top1"] for r in rows),
            "top3_count": sum(r["top3"] for r in rows),
            "top5_count": sum(r["top5"] for r in rows),
            "mrr": sum(r["rr"] for r in rows) / len(rows),
            "answered": len(ans) if rows[0]["answered"] is not None else None,
            "selective_top1": sum(r["top1"] for r in ans) / len(ans) if ans else None,
            "candidate_recall": sum(r["candidate_hits"] for r in rows)
            / sum(r["required"] for r in rows),
            "cpu_s": sum(r["cpu"] for r in rows)
            if all(r["cpu"] is not None for r in rows)
            else None,
            "root_set_micro": _micro(rows, "root_tp", "root_fp", "root_fn")
            if "root_tp" in rows[0]
            else None,
            "multiple_required_cases": sum(r["multiple"] for r in rows),
            "multiple_root_set_micro": _micro(multi, "root_tp", "root_fp", "root_fn")
            if multi
            else None,
            "exact_complete_set_count": sum(
                r["root_fn"] == 0 and r["root_fp"] == 0 for r in rows
            )
            if "root_tp" in rows[0]
            else None,
            "all_required_recalled_count": sum(r["root_fn"] == 0 for r in rows)
            if "root_tp" in rows[0]
            else None,
            "process_applicable_scored": len(subset),
            "edge_micro": _micro(subset, "edge_tp", "edge_fp", "edge_fn")
            if subset
            else None,
            "node_micro": _micro(subset, "node_tp", "node_fp", "node_fn")
            if subset
            else None,
            "fault_type_accuracy": None,
        }

    summary = {
        m: {
            "all": summ(rows),
            "systems": {
                g: summ([r for r in rows if r["system"] == g]) for g in grouped
            },
        }
        for m, rows in scored.items()
    }
    bootstrap = {}
    for candidate in ["conditional_residual", "competing_hypotheses"]:
        if candidate not in scored:
            continue
        for base in [
            "robust_max",
            "opsblaze_default",
            "opsblaze_default_metrics_traces",
        ]:
            if base not in scored:
                continue
            delta = np.array(
                [
                    a["top1"] - b["top1"]
                    for a, b in zip(scored[candidate], scored[base], strict=True)
                ]
            )
            # Few system clusters: enumerate empirical cluster bootstrap; not external validity.
            means = [
                np.mean(delta[[r["system"] == grp for r in scored[candidate]]])
                for grp in sorted(grouped)
            ]
            import itertools

            v = [np.mean(x) for x in itertools.product(means, repeat=len(means))]
            bootstrap[candidate + " minus " + base] = np.quantile(
                v, [0.025, 0.975]
            ).tolist()
    return {
        "frozen_predictions_sha256": pin,
        "scored_cases": len(targets),
        "methods": summary,
        "grouped_top1_delta_95": bootstrap,
        "case_results": dict(scored),
        "limits": "Rank hit means any required root/official alternative at k, not complete-set recovery. Missing/optional-only roots are not rank hits. Null means not measured, not correct; no fault-type classifier. Edges absent from the source's service graph count against precision, not proof of impossible causality. Across-system empirical bootstrap is descriptive.",
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("predictions", type=Path)
    ap.add_argument("custody_truth", type=Path)
    ap.add_argument("prediction_pin")
    a = ap.parse_args()
    print(
        json.dumps(
            grade(a.predictions, a.custody_truth, a.prediction_pin),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
