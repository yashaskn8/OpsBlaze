"""Independently compare the fixed read-only experiment without conflating review and triage."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import median

from backend.evaluation.banking_reference_env import (
    build_banking_qualification_fixtures,
)
from scripts.qualify_omega_xiii_agents import FIXED_TIME, TENANT
from scripts.replay_collective_truth_independent import DOMAINS

PRIMARY = ("isolated_triage", "core12", "extended19")
NEW = ("candidate_fusion", "candidate_plus_contradiction", "full_candidate")
PREFIX = "TITAN_OMEGA_XV_"


def blob(p, sha):
    b = p.read_bytes()
    if hashlib.sha256(b).hexdigest() != sha:
        raise ValueError("observation receipt hash mismatch")
    return b


# Digests were recorded from the independent captures at the 710a925 comparison.
# Older invocations naming --wire-pair keep working, but mutable inputs cannot
# be substituted. A genuinely new evaluation must supply its own frozen pins.
ARCHIVED_WIRE_SHA256 = (
    "d09d0ee1ea225d4ef9001d0ec5a819ecaf35ea14b5d4f98b307356650a3ae3fa",
    "02f05550c915d1e9874a93fb31ffe02299e4c7bebc480158f88135cc22c56f3e",
)


def read_wire_pair(paths=None, pins=None):
    if paths is None:
        if pins is not None:
            raise ValueError("schema capture pins require corresponding captures")
        return None
    expected = ARCHIVED_WIRE_SHA256 if pins is None else pins
    if len(paths) != 2 or len(expected) != 2:
        raise ValueError("expected an incumbent and candidate schema capture")
    # blob reads once; hashes and decodes the same immutable bytes.
    return tuple(json.loads(blob(p, h)) for p, h in zip(paths, expected, strict=True))


def load(p, sha, configs, expected):
    records = {}
    for ln in blob(p, sha).splitlines():
        r = json.loads(ln)
        key = r["configuration"], r["case_id"]
        if (
            key in records
            or key[0] not in configs
            or key[1] not in expected
            or r["effect_authorized"] is not False
            or r["promotion_eligible"] is not False
        ):
            raise ValueError("duplicate, unknown row, or unauthorized output")
        records[key] = r
    if set(records) != {(a, c) for a in configs for c in expected}:
        raise ValueError("missing trial")
    return records


def operating(preds, truth):
    if set(preds) != set(truth):
        raise ValueError("unpaired trial")
    counts = Counter()
    for k, p in preds.items():
        v = truth[k]
        if type(v) is not bool or p is not None and type(p) is not bool:
            raise ValueError("nonbinary outcome")
        counts["unknown_positive" if v else "unknown_negative"] += int(p is None)
        if p is not None:
            counts[["tn", "fp", "fn", "tp"][2 * int(v) + int(p)]] += 1
    r = {
        k: counts[k]
        for k in ("tp", "fp", "tn", "fn", "unknown_positive", "unknown_negative")
    }
    n = len(preds)
    dec = n - r["unknown_positive"] - r["unknown_negative"]
    right = r["tp"] + r["tn"]
    return {
        **r,
        "population": n,
        "answered": dec,
        "correct": right,
        "coverage": dec / n,
        "conditional_accuracy": right / dec if dec else None,
        "correct_per_all_incidents": right / n,
        "predictions": preds,
    }


def review_decision(row):
    review = row.get("collective_review")
    if (
        not isinstance(review, dict)
        or review["effect_authorized"] is not False
        or review["independence_proven"] is not False
    ):
        raise ValueError("missing authentic non-authorizing review")
    a = review["assets"]
    vals = {x["outcome"] for x in a}
    if any(x["effect_authorized"] is not False for x in a):
        raise ValueError("authority in analytical review")
    if vals - {
        "unknown",
        "insufficient_evidence",
        "contradicted",
        "review_required",
        "operational_anomaly",
        "suspicious_security_observation",
    }:
        raise ValueError("unknown candidate outcome; do not silently classify")
    if "suspicious_security_observation" in vals:
        return True
    if vals == {"operational_anomaly"}:
        return False
    return None


def summary(rows):
    return {
        "tries": len(rows),
        "wall_seconds_total": sum(r["wall_seconds"] for r in rows),
        "wall_seconds_median": median(r["wall_seconds"] for r in rows),
        "process_cpu_seconds_total": sum(r["process_cpu_seconds"] for r in rows),
        "real_role_statuses": dict(
            Counter(s for r in rows for s in r["status_by_role"].values())
        ),
        "unprivileged_runs": sum(not r["effect_authorized"] for r in rows),
    }


def grouped_compare(a, b):
    scalar = (
        "triage_suspicious",
        "verification",
        "abstained",
        "recommendations",
        "disagreements",
        "verified_citations",
        "graph_nodes",
    )
    delta = {k: [] for k in scalar}
    for cid in sorted(a):
        for k in scalar:
            if a[cid][k] != b[cid][k]:
                delta[k].append(cid)
    return delta


def score(base, base_sha, cand, cand_sha, rca, source, wire_pair=None):
    fixtures = build_banking_qualification_fixtures(tenant=TENANT, until=FIXED_TIME)
    labels = {f.scenario_id: f.expected_suspicious_detected for f in fixtures}
    controls = {f.scenario_id: f.expected_abstained for f in fixtures}
    if len(fixtures) != len(labels) or len(labels) != 14:
        raise ValueError("wrong existing controlled labels")
    configs = PRIMARY + tuple("domain_only_" + d for d in DOMAINS)
    cases = load(base, base_sha, configs, labels) | load(cand, cand_sha, NEW, labels)
    named = {k: {cid: cases[k, cid] for cid in labels} for k in (*configs, *NEW)}
    materialized_changed = []
    if wire_pair is not None:
        lhs, rhs = wire_pair
        if (
            lhs["fixture_source_git_blob"] != "8cc0869307da38cb1edec19e8b8e8abd17d68229"
            or rhs["fixture_source_git_blob"] != lhs["fixture_source_git_blob"]
            or set(lhs["cases"]) != set(labels)
            or set(rhs["cases"]) != set(labels)
        ):
            raise ValueError("not the same immutable fixture source/population")
        for cid in labels:
            a, b = lhs["cases"][cid], rhs["cases"][cid]
            if (
                a["explicit"] != b["explicit"]
                or a["explicit_by_channel"] != b["explicit_by_channel"]
            ):
                raise ValueError(
                    "explicitly supplied evidence changed; no paired claim"
                )
            if a["all"] != b["all"]:
                materialized_changed.append(
                    {
                        "id": cid,
                        "incumbent_all": a["all"],
                        "candidate_all": b["all"],
                        "common_explicit": a["explicit"],
                        "changed_after_schema": [
                            k
                            for k in a["full_by_channel"]
                            if a["full_by_channel"][k] != b["full_by_channel"].get(k)
                        ],
                    }
                )
    for cfg, rows in named.items():
        for cid, row in rows.items():
            expected_input = (
                wire_pair[1 if cfg in NEW else 0]["cases"][cid]["all"]
                if wire_pair is not None
                else named["isolated_triage"][cid]["input_sha256"]
            )
            if row["input_sha256"] != expected_input:
                raise ValueError(
                    "different raw input across same-version execution arms"
                )
    arms = {}
    for cfg in PRIMARY:
        out = named[cfg]
        arms[cfg] = {
            "evidence": "executed native signed-policy path",
            "primary": operating(
                {k: r["triage_suspicious"] for k, r in out.items()}, labels
            ),
            "resources": summary(out.values()),
        }
    independent = {}
    for role in DOMAINS:
        rr = named["domain_only_" + role]
        vals = {}
        for key, r in rr.items():
            o = r["domains"].get(role)
            if set(r["domains"]) - {role}:
                raise ValueError("cross-role contamination")
            vals[key] = (
                bool(o["suspicious"]) if o and o["status"] == "completed" else None
            )
        independent[role] = operating(vals, labels)
    derived = {}
    for cid in labels:
        xs = [stats["predictions"][cid] for stats in independent.values()]
        derived[cid] = (
            True if True in xs else False if all(x is False for x in xs) else None
        )
    arms["independent_unfused"] = {
        "evidence": "seven separately executed real signed-policy paths per case; no invented single decision",
        "primary": None,
        "individual_role_readouts": independent,
        "secondary_any_positive_with_full_negative_coverage": operating(
            derived, labels
        ),
        "resources": summary(
            [row for d in DOMAINS for row in named["domain_only_" + d].values()]
        ),
    }
    for cfg in NEW:
        rr = named[cfg]
        pred = {cid: review_decision(r) for cid, r in rr.items()}
        arms[cfg] = {
            "evidence": "actual signed execution; conservative case-level review readout, not a compromise verdict, not equivalent to triage",
            "review_readout": operating(pred, labels),
            "same_triage_endpoint": operating(
                {k: r["triage_suspicious"] for k, r in rr.items()}, labels
            ),
            "resources": summary(rr.values()),
            "by_asset_outcome_counts": dict(
                Counter(
                    a["outcome"]
                    for r in rr.values()
                    for a in r["collective_review"]["assets"]
                )
            ),
            "verdicts": dict(Counter(str(r["verification"]) for r in rr.values())),
        }
    comparisons = {
        a + "->" + b: grouped_compare(named[a], named[b])
        for a, b in (
            ("isolated_triage", "core12"),
            ("core12", "extended19"),
            ("extended19", "full_candidate"),
            (NEW[0], NEW[1]),
            (NEW[1], NEW[2]),
        )
    }
    review_rows = {}
    for cid, expected in labels.items():
        r = named["full_candidate"][cid]
        assets = r["collective_review"]["assets"]
        review_rows[cid] = {
            "incident_readout": review_decision(r),
            "triage_endpoint": r["triage_suspicious"],
            "expected_suspicious": expected,
            "fixture_expects_runtime_abstention": controls[cid],
            "actual_runtime_abstention": r["abstained"],
            "asset_count": len(assets),
            "outcome_counts": dict(Counter(a["outcome"] for a in assets)),
            "all_references_resolved_and_fresh_not_established": True,
            "graph_disagreements": r["disagreements"],
            "rec_verdict": r["verification"],
            "authorizing": False,
        }
    caps = {
        "study": "Published pre-existing synthetic banking fixtures, fixed before improvements. Baseline 140 native runs (10 per case), candidate 42 (3 per case); only 14 unique incidents and no field labels. All seven grouped conditions are distinguishable; native unfused domains have no collective scalar, so a conservative secondary rule is labeled. No posterior probability, independent sensors, verified compromise, or effect.",
        "source_candidate": source,
        "source_incumbent": "7d1e950f3bfcc6b3f8ba281b72876cfacef26a6e",
        "reference_predictions_sha256": base_sha,
        "candidate_predictions_sha256": cand_sha,
        "outcomes_source": "backend/evaluation/banking_reference_env.py at base; expected_suspicious_detected and expected_abstained distinct contracts.",
        "no_held_tuning": True,
        "status": "PARTIAL",
        "external_production_acceptance": False,
        "effect_authorized": False,
    }
    caps["input_matching"] = {
        "exact_materialized_identical": len(labels) - len(materialized_changed),
        "common_explicit_authored": len(labels),
        "materialization_changed": materialized_changed,
        "note": "Three finance fixture representations can legitimately acquire new default schema fields; those changes are explicitly recorded and are part of the candidate intervention, not new measurements."
        if materialized_changed
        else "Exact materialized inputs matched.",
    }
    art_collective = {
        **caps,
        "matched_arms": arms,
        "case_level_review": review_rows,
        "readout_caution": "Comparisons on unchanged triage endpoint are directly matched. Conservative review readout treats suspicious as positive, all reviewed assets operational as a no-suspicion observation, any unresolved/empty-only set as abstention. The last category is not a true negative. Uniquely sourced corroboration is not statistically validated independence.",
    }
    art_joint = {
        **caps,
        "actual_signed_joint_removals": {
            "candidate_fusion": [
                "adversarial_verification",
                "independent_verification",
            ],
            "candidate_plus_contradiction": ["independent_verification"],
        },
        "observed_changes": comparisons,
        "isolated_domains": independent,
        "prior_23_configuration_control": "docs/engineering/omega_xiv_runtime_956fd81/TITAN_OMEGA_XIII_AGENT_ABLATION.json (different revision, separate known controls)",
        "not_measured": [
            "Every single role deletion on this cumulative candidate",
            "Correlated field outage distributions",
            "Cross-provider impact",
            "External production acceptance",
        ],
    }
    full = json.loads(
        blob(rca, "036845b2ce306e86e9bcb40210809084ba4366dd65e8e3045b34936ea9507c48")
    )
    art_fuse = {
        **caps,
        "public_shared_input_dev": {
            "fixed_case_count": len(full["cases"]),
            "common_measurements_all_methods": True,
            "same_source_families": full["clone_and_disagreement"],
            "metrics": full["metrics"],
            "source_receipt": "docs/engineering/OMEGA_XV_EXPOSED_RCA_FUSION_ABLATION.json",
            "sha256": "036845b2ce306e86e9bcb40210809084ba4366dd65e8e3045b34936ea9507c48",
        },
        "runtime_review_and_triage": {
            m: {k: z for k, z in arms[m].items() if k not in ("resources", "evidence")}
            for m in NEW
        },
        "conclusion": "Clone-invariance improved but family-weighted reciprocal rank fusion did not outperform the best isolated RCA top-1. Runtime review abstention and classification must not be advertised as a new increase in field accuracy. Cohorts here are not mixed or joined.",
    }
    return {
        "COLLECTIVE_INTELLIGENCE_EVALUATION": art_collective,
        "JOINT_ABLATION": art_joint,
        "EVIDENCE_FUSION_COMPARISON": art_fuse,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for k in ("base", "candidate", "rca", "out"):
        p.add_argument(k, type=Path)
    for k in ("base_sha", "candidate_sha", "candidate_source"):
        p.add_argument(k)
    p.add_argument("--wire-pair", type=Path, nargs=2)
    p.add_argument("--wire-sha256", nargs=2, metavar=("INCUMBENT", "CANDIDATE"))
    a = p.parse_args()
    out = score(
        a.base,
        a.base_sha,
        a.candidate,
        a.candidate_sha,
        a.rca,
        a.candidate_source,
        read_wire_pair(a.wire_pair, a.wire_sha256),
    )
    a.out.mkdir(exist_ok=True, parents=True)
    for key, data in out.items():
        target = a.out / (PREFIX + key + ".json")
        with target.open("x") as f:
            json.dump(data, f, sort_keys=True, indent=2, allow_nan=False)
            f.write("\n")
