"""Audit exposed metrics-only RCA comparisons without using an experiment's scorer."""

import argparse
import hashlib
import json
from pathlib import Path


def check(condition, message):
    if not condition:
        raise ValueError(message)


def audit(report, data):
    x = json.loads(report.read_text())
    check(x["scope"] == "metrics", "this audit is not a full multimodal comparison")
    files = x["raw_input_sha256"]
    total_bytes = 0
    for key, sha in files.items():
        parts = tuple(key.split("/"))
        check(
            all(s and s not in {"..", "."} for s in parts) and len(parts) in (2, 3),
            "invalid catalog key",
        )
        path = (
            data / ("_".join(parts[:-1]) if len(parts) == 3 else parts[0]) / parts[-1]
        )
        with path.open("rb") as stream:
            check(
                hashlib.file_digest(stream, "sha256").hexdigest() == sha,
                "raw source digest mismatch",
            )
        total_bytes += path.stat().st_size
    arms = {}
    for method, rows in x["per_case"].items():
        entries = {r["case_id"]: r for r in rows}
        check(len(entries) == len(rows) == 43, "missing/duplicate case identities")
        for r in entries.values():
            rank = r["rank"]
            check(
                type(r["abstain"]) is bool and type(r["in_candidates"]) is bool,
                "bad decision flag",
            )
            check(
                rank is None
                if not r["in_candidates"]
                else type(rank) is int and 1 <= rank <= r["candidate_count"],
                "rank outside cohort",
            )
            check(
                r["top1"] == r["top3"][0] and (rank == 1) == (r["top1"] == r["root"]),
                "invalid rank-1 receipt",
            )
            check(
                (rank is not None and rank <= 3) == (r["root"] in r["top3"]),
                "invalid top-3 receipt",
            )
            if rank is not None and rank <= 3:
                check(r["top3"][rank - 1] == r["root"], "top-3 order disagrees")
        arms[method] = entries
    base = arms["v4"]
    summary = {}
    for method, entries in arms.items():
        check(set(entries) == set(base), "unpaired methods")
        for k, r in entries.items():
            check(
                all(
                    base[k][f] == r[f]
                    for f in ["date", "system", "root", "candidate_count"]
                ),
                "changed scored population",
            )

        def hit(r, cut=1):
            return not r["abstain"] and r["rank"] is not None and r["rank"] <= cut

        summary[method] = {
            "forced_top1": sum(r["rank"] == 1 for r in entries.values()),
            "actionable_top1": sum(hit(r) for r in entries.values()),
            "actionable_top3": sum(hit(r, 3) for r in entries.values()),
            "actionable_mrr": sum(
                1 / r["rank"]
                for r in entries.values()
                if not r["abstain"] and r["rank"] is not None
            )
            / len(entries),
            "answered": sum(not r["abstain"] for r in entries.values()),
            "actionable_wins_vs_v4": sum(
                hit(r) and not hit(base[k]) for k, r in entries.items()
            ),
            "actionable_losses_vs_v4": sum(
                not hit(r) and hit(base[k]) for k, r in entries.items()
            ),
        }
    test_cases = set()
    folds = x["pairwise_folds"]
    for f in folds:
        train = set(f["train_case_ids"])
        test = set(f["test_case_ids"])
        check(
            not train & test and train | test == set(base),
            "incomplete or non-independent date fold",
        )
        check(not test & test_cases, "evaluated a case twice")
        test_cases.update(test)
        check(
            all(base[k]["date"] == f["test_date"] for k in test)
            and all(base[k]["date"] != f["test_date"] for k in train),
            "date crossing",
        )
    check(test_cases == set(base), "non-exhaustive fold coverage")
    return {
        "scope": "RAW_INPUT_DIGEST_AND_RANK_RECEIPT_RECONCILIATION, NOT AN INDEPENDENT SCORER IMPLEMENTATION",
        "source_receipt_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
        "raw_files_verified": len(files),
        "raw_bytes_verified": total_bytes,
        "case_count": len(base),
        "date_folds": len(folds),
        "metrics": summary,
        "limits": "Exposed retrospective metrics-only, injection-time-informed historical localization. Later dates can train earlier test-date folds. No whole-system holdout. No prospective or production claim.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report", required=True, type=Path)
    p.add_argument("--data", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    a = p.parse_args()
    a.out.write_text(json.dumps(audit(a.report, a.data), indent=2) + "\n")
