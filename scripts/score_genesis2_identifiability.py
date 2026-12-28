"""Custody-only aggregate DEV root-evidence availability; never infer labels in learner."""

import argparse
import hashlib
import itertools
import json
from collections import Counter
from pathlib import Path

from scripts.score_genesis2_rca import pinned
from scripts.score_genesis_rca import _matching


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def grade(cards_path, cards_pin, ref_path, ref_pin, key_path):
    cards = pinned(cards_path, cards_pin)
    ref = pinned(ref_path, ref_pin)
    keys = json.loads(key_path.read_text())
    truth = {x["case_id"]: x for x in keys}
    if (
        len(truth) != len(keys)
        or set(cards) != set(truth)
        or set(ref) != set(truth)
        or not all(x["split"] in {"dev", "exposed_dev"} for x in keys)
    ):
        raise ValueError("only exact declared DEV cohorts are eligible")
    counts = Counter()
    pair_counts = Counter()
    by_root_selected = {True: Counter(), False: Counter()}
    for cid, key in truth.items():
        c = cards[cid]
        r = ref[cid]
        if c["candidate_roster"] != r["candidate_roster"] or set(
            c["service_cards"]
        ) != set(c["candidate_roster"]):
            raise ValueError("nonmatching observational roster")
        accepted = {}
        optional = set()
        for f in key["faults"]:
            aliases = {f["service"], *f["also_accept"]}
            if f["role"] == "required":
                accepted.setdefault(f["service"], set()).update(aliases)
            elif f["role"] == "optional":
                optional.update(aliases)
        wanted = set.union(*accepted.values())
        root_cards = c["service_cards"]
        strong_pool = {
            s for s, v in root_cards.items() if v["reference_strong_strata"] > 0
        }
        picked = set(r["methods"]["reference_joint_set"]["roots"])
        counts["cases"] += 1
        counts["required_roots"] += len(accepted)
        counts["required_roster_matching"] += _matching(set(root_cards), accepted)
        counts["strong_pool_services"] += len(strong_pool)
        counts["strong_pool_required_matching"] += _matching(strong_pool, accepted)
        counts["strong_pool_not_required_or_optional"] += len(
            strong_pool - wanted - optional
        )
        counts["selected_services"] += len(picked)
        counts["selected_required_matching"] += _matching(picked, accepted)
        counts["selected_not_required_or_optional"] += len(picked - wanted - optional)
        pairs = {frozenset(p["services"]): p for p in c["pairs"]}
        for canonical, alternatives in accepted.items():
            row = root_cards.get(canonical)
            if row is None:
                counts["canonical_outside_roster"] += 1
                continue
            checks = {
                "canonical_roster": True,
                "both_phase_spans": all(
                    row[p]["observed_validated_spans"] > 0
                    for p in ("normal", "abnormal")
                ),
                "incident_gauge": row["abnormal"]["named_gauge_rows"] > 0,
                "both_phase_gauge": all(
                    row[p]["named_gauge_rows"] > 0 for p in ("normal", "abnormal")
                ),
                "incident_sum": row["abnormal"]["named_sum_rows"] > 0,
                "incident_hist": row["abnormal"]["named_histogram_rows"] > 0,
                "incident_log": row["abnormal"]["named_log_rows"] > 0,
                "incident_explicit_error_log": row["abnormal"][
                    "explicit_error_level_log_rows"
                ]
                > 0,
                "incident_span": row["abnormal"]["observed_validated_spans"] > 0,
                "incident_known_span_status": row["abnormal"]["known_span_status_count"]
                > 0,
                "incident_explicit_span_error": row["abnormal"][
                    "explicit_span_error_count"
                ]
                > 0,
                "incident_direct_error_no_observed_failed_child": row["abnormal"][
                    "error_without_observed_failed_child_count"
                ]
                > 0,
                "reference_matched_stratum": row["reference_matched_strata"] > 0,
                "reference_strong_stratum": row["reference_strong_strata"] > 0,
                "reference_strong_error_stratum": row[
                    "reference_strong_known_error_strata"
                ]
                > 0,
                "reference_strong_exclusive_time_stratum": row[
                    "reference_strong_exclusive_time_strata"
                ]
                > 0,
                "reference_unique_witness": row["reference_unique_witness_traces"] > 0,
                "comparable_request_positive": row["request_comparable_positive_traces"]
                > 0,
                "comparable_request_negative": row["request_comparable_negative_traces"]
                > 0,
                "both_comparable_request_signs": row[
                    "request_comparable_positive_traces"
                ]
                > 0
                and row["request_comparable_negative_traces"] > 0,
                "comparable_local_witness": row[
                    "request_comparable_local_witness_traces"
                ]
                > 0,
                "any_accepted_in_strong_pool": bool(alternatives & strong_pool),
                "canonical_has_indistinguishable_nonroot_exposure": any(
                    q["same_nonempty_comparable_request_exposures"]
                    and canonical in pair
                    and bool(pair - wanted - optional)
                    for pair, q in pairs.items()
                ),
            }
            picked_alias = bool(alternatives & picked)
            by_root_selected[picked_alias]["canonical_roots"] += 1
            for name, flag in checks.items():
                if flag:
                    counts[name] += 1
                    by_root_selected[picked_alias][name] += 1
        for a, b in itertools.combinations(sorted(accepted), 2):
            pair_counts["canonical_required_pairs"] += 1
            p = pairs.get(frozenset((a, b)))
            if p is None:
                pair_counts["pair_outside_roster"] += 1
                continue
            left = root_cards[a]["reference_strong_strata"] > 0
            right = root_cards[b]["reference_strong_strata"] > 0
            if left and right:
                pair_counts["both_strong_reference"] += 1
            elif left or right:
                pair_counts["one_strong_reference"] += 1
            else:
                pair_counts["neither_strong_reference"] += 1
            if p["same_nonempty_comparable_request_exposures"]:
                pair_counts["same_nonempty_request_exposures"] += 1
            if all(v > 0 for v in p["reference_local_unique_witness_counts"]):
                pair_counts["both_unique_reference_witness"] += 1
            if p["request_positive_jaccard"] is not None:
                pair_counts["positive_jaccard_available"] += 1
            if p["request_negative_jaccard"] is not None:
                pair_counts["negative_jaccard_available"] += 1
            if p["reference_local_witness_jaccard"] is not None:
                pair_counts["reference_jaccard_available"] += 1
    return {
        "card_sha256": cards_pin,
        "reference_sha256": ref_pin,
        "custody_key_sha256": digest(key_path),
        "aggregate_evidence_counts": dict(counts),
        "required_pair_counts": dict(pair_counts),
        "canonical_evidence_by_accepted_alias_nominated": {
            "yes": dict(by_root_selected[True]),
            "no": dict(by_root_selected[False]),
        },
        "limits": "DEVELOPMENT ONLY: canonical publisher-required service evidence availability, official accepted aliases separate. Nominated counts per alias may overlap across roots; matching counts one-to-one. Strong/no-witness is method-specific representation, not definitive identifiability or causal truth. No physical host/infrastructure identity in input. No raw/individual root outputs.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cards", type=Path)
    p.add_argument("cards_pin")
    p.add_argument("reference", type=Path)
    p.add_argument("reference_pin")
    p.add_argument("truth", type=Path)
    a = p.parse_args()
    print(
        json.dumps(
            grade(a.cards, a.cards_pin, a.reference, a.reference_pin, a.truth),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )
