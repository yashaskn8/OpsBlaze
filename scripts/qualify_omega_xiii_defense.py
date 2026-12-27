"""Offline archived observation diagnostics. Read local research data; never fetch or contact targets."""

from __future__ import annotations
import argparse
import csv
import hashlib
import json
import math
import random
import re
from collections import Counter
from pathlib import Path

from backend.archived_auth import auth_outcome
from backend.historical_incident_engine import detect_historical_log_window_anomaly

BASELINE = "757900dbf4c6c4ab808cdf2a596dd2321f047117"
LOGHUB = "dd61d0952749ee7963bde24220d1be5ede023033"
FILES = {
    "OpenSSH": "c0996a11545f4b94b435993760afa441a9e373f7bfc9e787afdb8e62f65acb4f",
    "Linux": "7c86d7b0ecb961a25f00d9475a154df97613b9974f31ce142a146caa2017c71e",
    "Apache": "54331d12eedf513f2127f4d89f0284c8b15fddfa5471103abf9db2c73d737778",
    "OpenStack": "ecc88e7909777181824260e9bdacd1469bd24d55131d6fc14e9c8c17edc49ff0",
}
# Explicit tags assigned by analyst to publisher's parsing templates, NOT incident labels.
TAGGED_FAILURE = {
    "OpenSSH": {
        "E4",
        "E5",
        "E8",
        "E9",
        "E10",
        "E14",
        "E15",
        "E16",
        "E17",
        "E19",
        "E20",
    },
    "Linux": {"E13", "E14", "E15", "E16", "E17", "E18", "E19", "E31", "E61"},
    "OpenStack": set(),
    "Apache": set(),
}
# Pinned XII _SSH_FAIL_RE observation predicate; not the previously reported per-IP classifier.
LEGACY = re.compile(
    r"(Failed password|Invalid user|authentication failure|POSSIBLE BREAK-IN ATTEMPT|Did not receive identification string|Connection closed by authenticating user)",
    re.IGNORECASE,
)


def fraction(a, b):
    return round(a / b, 7) if b else None


def summarize(conf):
    tp, fp, tn, fn = [conf[k] for k in [(1, 1), (0, 1), (0, 0), (1, 0)]]
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": fraction(tp, tp + fp),
        "recall": fraction(tp, tp + fn),
        "specificity": fraction(tn, tn + fp),
        "fpr": fraction(fp, tn + fp),
        "f1": fraction(2 * tp, 2 * tp + fp + fn),
    }


def score(rows, scheme):
    return Counter((row["label"], int(row[scheme])) for row in rows)


def grouped_ci(rows, scheme):
    # Group equivalent upstream templates; repeated messages need not be independent.
    per_template = {}
    for r in rows:
        per_template.setdefault(r["template"], Counter())[
            (r["label"], int(r[scheme]))
        ] += 1
    groups = list(per_template.values())
    rng = random.Random(413)
    samples = []
    for _ in range(250):
        total = Counter()
        for group in rng.choices(groups, k=len(groups)):
            total.update(group)
        val = summarize(total)["f1"]
        if val is not None:
            samples.append(val)
    samples.sort()
    return {
        "units": "upstream template IDs",
        "resamples": 250,
        "defined": len(samples),
        "f1_95_percentile": [
            samples[round((len(samples) - 1) * p)] for p in (0.025, 0.975)
        ]
        if samples
        else None,
    }


def calibrated(train, test, scheme):
    # Fit P(observed failure | extraction verdict) on source only, score target only.
    counts = Counter((r[scheme], r["label"]) for r in train)
    probs = {
        k: (counts[k, 1] + 0.5) / (counts[k, 0] + counts[k, 1] + 1)
        for k in (False, True)
    }
    n = len(test)
    return {
        "method": "Jeffreys-smoothed conditional Bernoulli per extraction verdict",
        "training_rows": len(train),
        "target_rows": n,
        "training_only_probabilities": {str(k): round(v, 7) for k, v in probs.items()},
        "brier": round(sum((probs[r[scheme]] - r["label"]) ** 2 for r in test) / n, 7),
        "negative_log_likelihood": round(
            -sum(
                math.log(probs[r[scheme]] if r["label"] else 1 - probs[r[scheme]])
                for r in test
            )
            / n,
            7,
        ),
    }


def run(directory):
    sources = {}
    data = {}
    contents = {}
    ops = {}
    for family, digest in FILES.items():
        fn = directory / (family + ".csv")
        if not fn.is_file() and family == "OpenStack":
            fn = directory / "openstack.csv"
        if hashlib.sha256(fn.read_bytes()).hexdigest() != digest:
            raise ValueError(
                f"{family}: file digest mismatch; refusing to change evaluation population"
            )
        with fn.open(encoding="utf-8", newline="") as stream:
            original = list(csv.DictReader(stream))
        rows = []
        outs = Counter()
        for r in original:
            body = r["Content"]
            out = auth_outcome(body)
            outs[out] += 1
            rows.append(
                {
                    "id": r["LineId"],
                    "template": r["EventId"],
                    "label": int(r["EventId"] in TAGGED_FAILURE[family]),
                    "xii": bool(LEGACY.search(body)),
                    "xiii": out in {"failure", "failure_summary"},
                }
            )
        data[family] = rows
        contents[family] = {r["Content"] for r in original}
        sources[family] = {
            "sha256": digest,
            "source": f"https://github.com/logpai/loghub/blob/{LOGHUB}/{family}/{family}_2k.log_structured.csv",
            "rows": len(rows),
            "unique_bodies": len(contents[family]),
            "unique_templates": len({r["template"] for r in rows}),
            "outcome_counts": dict(outs),
            "reference_failure_template_ids": sorted(TAGGED_FAILURE[family]),
            "both_models_full_row_coverage": True,
            "reference_is_explicit_failure_evidence_not_breach_or_independent_truth": True,
            "baseline": summarize(score(rows, "xii")),
            "candidate": summarize(score(rows, "xiii")),
            "grouped_diagnostics": {s: grouped_ci(rows, s) for s in ("xii", "xiii")},
            "all_errors_by_source_line_id": {
                s: [r["id"] for r in rows if r[s] != r["label"]]
                for s in ("xii", "xiii")
            },
        }
        if family == "OpenStack":
            # Ordered in-source row blocks; not authentic asset-time windows.
            records = [
                {
                    "lines": len(block),
                    "levels": dict(Counter(x["Level"] for x in block)),
                    "distinct_templates": len({x["EventId"] for x in block}),
                }
                for block in (original[i : i + 20] for i in range(0, len(original), 20))
            ]
            preds = [
                detect_historical_log_window_anomaly(r, dataset="openstack")
                for r in records
            ]
            ops = {
                "cases": len(records),
                "window": "non-overlapping blocks of 20 sample rows",
                "anomaly_flags": sum(p["predicted_anomaly"] for p in preds),
                "security_claims": sum(p["predicted_security_incident"] for p in preds),
                "reference": "adversary involvement unlabelled; claims not supported by severity/volume alone; not a measured compromise FPR",
            }
    return {
        "schema": "omega_xiii_defense_observation_diagnostics_v1",
        "baseline_revision": BASELINE,
        "archived_observation_extraction": sources,
        "operational_discrimination": ops,
        "cross_dataset_calibration": {
            f"{src}_to_{dst}": {
                s: calibrated(data[src], data[dst], s) for s in ("xii", "xiii")
            }
            | {"exact_message_overlap": len(contents[src] & contents[dst])}
            for src, dst in [("OpenSSH", "Linux"), ("Linux", "OpenSSH")]
        },
        "scientific_scope": {
            "exposure": "EXPOSED_DIAGNOSTIC_ALL_4_SAMPLES; both classifier and reference template definitions were inspected; cross-source calibration does not cure developer exposure",
            "target": "Explicit reported authentication outcome including summaries. Nonpositive means no explicit failed outcome in this message, NOT a benign subject. Include all rows; occurrence summaries count as one report, not multiple attempts.",
            "reference": "Producer template labels annotated for this task by developer, not independent incident adjudication. Neither detector reads EventId, EventTemplate, LineId or source identity.",
            "calibration": "Only the source dataset estimates eligibility-bin probabilities. Brier and NLL measure observation-label calibration, not compromise probability. No ensemble or confidence score confers authority.",
            "sampling": "Each published 2k excerpt is a sample. Per-asset-day false alerts, latency, full event chronology and independent generalization cannot be inferred.",
            "legacy": "XII per-entity F1 results are different tasks: the label and predictor both consume failure counts and break-in substrings. All lines are aggregated per IP before sorting IPs by first occurrence, not disjoint five-minute fit/test windows. A bare rhost field is not proof of breach. Prior reported F1 is not independent ground truth.",
            "ground_truth": "No independently adjudicated compromise labels, no external hidden holdout, no banking infrastructure access; no production qualification.",
            "license": "Research/academic usage; no raw logs or identifiers committed. LogHub: A Large Collection of System Log Datasets for AI-driven Log Analytics (ISSRE 2023) and Loghub 2.0 (ISSTA 2024). See upstream sources and LICENSE.",
            "dataset_age": "Historical platform-specific sources; public full SSH and Linux sources span 28.4 and 263.9 days respectively per upstream metadata; samples cannot justify current-estate performance.",
            "transport": "Full Zenodo SSH.tar.gz and Linux.tar.gz returned HTTP 403 in this run; the four official 2k CSVs above were actually acquired and evaluated separately, not claimed as full reproduction.",
        },
        "real_world_effect_authorized": False,
        "promotion_eligible": False,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--input-dir", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--controls-baseline", type=Path)
    ap.add_argument("--controls-candidate", type=Path)
    ap.add_argument("--transfer", type=Path)
    args = ap.parse_args()
    report = run(args.input_dir)
    if (args.controls_baseline is None) != (args.controls_candidate is None):
        ap.error("supply both controls artifacts for a paired comparison")
    if args.controls_baseline is not None:
        before = json.loads(args.controls_baseline.read_text())
        after = json.loads(args.controls_candidate.read_text())
        for name in ("identity", "compromise_authority", "published_applicability"):
            if before[name].keys() != after[name].keys():
                raise ValueError("case IDs differ between paired runs")
            for case, old in before[name].items():
                ref = "expected_pattern" if name == "identity" else "expected"
                if old[ref] != after[name][case][ref]:
                    raise ValueError("reference changed between runs")
        report["paired_entrypoint_controls"] = {"baseline": before, "candidate": after}
    if args.transfer:
        obj = json.loads(args.transfer.read_text())
        report["external_maintainer_fixture_transfer"] = {
            "artifact": args.transfer.name,
            "sha256": hashlib.sha256(args.transfer.read_bytes()).hexdigest(),
            "qualified_rows": obj["qualified_rows"],
            "results": {
                k: {m: v[m] for m in ("n", "matched", "abstained", "counts")}
                for k, v in obj["all_eligible"].items()
            },
            "revised_candidate_exposed": True,
        }
    report["method_references"] = [
        {
            "source": "https://github.com/logpai/loghub",
            "method": "Compare identical messages under fixed publisher template records; four input digests and all error line IDs preserved in result.",
            "limits": "Developer-selected semantics, not forensically adjudicated incidents; repeated templates cluster.",
            "license": "Research/academic use with attribution.",
            "cost": "Linear scan plus 250 template-cluster resamples.",
        },
        {
            "source": "https://csrc.nist.gov/pubs/sp/800/61/r3/final",
            "method": "Separate evidence correlation/triage from incident confirmation and real effects.",
            "implementation": "historical_incident_engine and security_app_finance require distinct evidence/subjects, causal timing, and independent adjudication for high authority.",
            "limits": "Caller-supplied trust metadata is not itself attestation verification. No external effects authorized.",
            "cost": "Bounded grouping plus sorting O(n log n). NIST guidance summarized, no code copied.",
        },
        {
            "source": "https://opentelemetry.io/docs/specs/semconv/general/events/",
            "method": "Separate structured event action/outcome and domain, do not infer credential compromise from severity.",
            "license": "No third-party code copied; event semantics referenced.",
            "limits": "Pseudonymous principals must remain consistent across related events; otherwise abstain.",
        },
        {
            "source": "https://packaging.python.org/en/latest/specifications/name-normalization/",
            "method": "Normalize runs of punctuation only for PyPI. Other supported ecosystems use exact package identity, not Python substitutions.",
            "cost": "O(name length).",
            "limits": "Not a new general-purpose dependency version engine.",
        },
        {
            "source": "https://ossf.github.io/osv-schema/",
            "method": "Incomplete, contradictory or reversed ranges abstain. Advisory match alone remains exposure.",
            "cost": "Bounded version tokens, linear number of package records.",
            "limits": "Industry data quality, richer ecosystem-specific versions and transitive alias conflicts remain out of scope.",
        },
        {
            "source": "https://man.openbsd.org/sshd_config",
            "method": "Separate an explicit authentication outcome from connection warnings, identity negotiation and account policy refusals. The revised broad classifier addresses session-outcome semantics without inflating credential failure counts.",
            "limits": "The detector is not OpenSSH itself and intentionally abstains on unknown messages.",
        },
        {
            "source": "https://github.com/elastic/elastic-package/blob/main/docs/howto/pipeline_testing.md",
            "method": "Use separate provider-maintained expected event outcomes, never as detector inputs; report all eligibility filters and abstentions.",
            "license": "Expected fixture data read locally; pin manifest only. Elastic package repository default Elastic License v2 (per subtrees).",
            "limits": "Curated integration fixtures, not an unseen enterprise field deployment.",
        },
    ]
    report["reproduction"] = {
        "directions": "Download only the listed research inputs into a private data directory; raw records must not be committed. Use the same pinned baseline/candidate checkouts. Keep the frozen snapshot script for transfer. The reference manifest for external files is in docs/engineering/omega_xiii_auth_fixture_manifest.json.",
        "commands": [
            "PYTHONPATH=<baseline-checkout> python <candidate>/scripts/qualify_omega_xiii_identity_controls.py --openstack-dir <pinned-openstack> --output <before.json>",
            "PYTHONPATH=<candidate-checkout> python <candidate>/scripts/qualify_omega_xiii_identity_controls.py --openstack-dir <pinned-openstack> --output <after.json>",
            "PYTHONPATH=. python scripts/qualify_omega_xiii_auth_transfer.py --input-dir <provider-fixtures> --output docs/engineering/TITAN_OMEGA_XIII_AUTH_TRANSFER.json",
            "PYTHONPATH=. python scripts/qualify_omega_xiii_defense.py --input-dir <loghub2k> --controls-baseline <before.json> --controls-candidate <after.json> --transfer docs/engineering/TITAN_OMEGA_XIII_AUTH_TRANSFER.json --output docs/engineering/TITAN_OMEGA_XIII_DEFENSIVE_SECURITY_EVALUATION.json",
        ],
        "network_at_evaluation": False,
    }
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
