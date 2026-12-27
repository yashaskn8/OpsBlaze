"""Verify negative-transfer denominators against fixed raw sources; never fit or tune.

Only aggregate counts are written. Reported prediction counts are cross-checked,
not independently regenerated. SMD full decision masks are not retained. This
cannot establish external-field performance or justify promotion.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

MACHINES = ("machine-1-1", "machine-2-1", "machine-3-1")
C = ("tp", "fp", "tn", "fn")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def smd(root: Path, report: Path) -> dict:
    doc = json.loads(report.read_text())
    require(set(doc["machines"]) == set(MACHINES), "changed SMD population")
    totals = {k: Counter() for k in ("incumbent", "candidate")}
    raw = {}
    for name in MACHINES:
        for k in ("test", "test_label"):
            p = root / k / (name + ".txt")
            require(
                sha256(p) == doc["sha256"][k + "/" + name], "SMD source digest mismatch"
            )
        labels = (root / "test_label" / (name + ".txt")).read_text().splitlines()
        require(set(labels) == {"0", "1"}, "nonbinary label")
        n, pos = len(labels), labels.count("1")
        runs = sum(
            x == "1" and (i == 0 or labels[i - 1] == "0") for i, x in enumerate(labels)
        )
        m = doc["machines"][name]
        require(n == m["n"], "row count differs")
        raw[name] = {"rows": n, "positives": pos, "events": runs}
        for model, sums in totals.items():
            q = m[model]
            require(
                all(type(q["point"][k]) is int and q["point"][k] >= 0 for k in C),
                "invalid counts",
            )
            tp, fp, tn, fn = (q["point"][k] for k in C)
            require((tp + fn, fp + tn) == (pos, n - pos), "label confusion mismatch")
            require(
                q["ranges"] == runs
                and q["ranges_with_new_page"] == len(q["detected_latency_samples"]),
                "event mismatch",
            )
            sums.update({k: q["point"][k] for k in C})
            sums.update(
                {k: q[k] for k in ("ranges", "ranges_with_new_page", "false_pages")}
            )
    for model, sums in totals.items():
        pooled = doc["pooled"][model]
        for k, v in sums.items():
            require(v == (pooled["point"][k] if k in C else pooled[k]), "pool differs")
    return {
        "raw": raw,
        "totals": totals,
        "population": "three exposed public machines; no field claims",
        "qualifier": "six source digests and publisher labels checked; decision-mask replay not repeated",
    }


def rba(sources: list[Path], report: Path) -> dict:
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    doc = json.loads(report.read_text())
    result = {}
    for source, k, expected in zip(
        sources,
        ("validation", "held_apart"),
        doc["mirror_sha256_of_complete_files"],
        strict=True,
    ):
        require(sha256(source) == expected, "RBA frozen source digest mismatch")
        f = pq.ParquetFile(source)
        n, yes, successful_yes = 0, 0, 0
        for b in f.iter_batches(
            columns=["Login Successful", "Is Account Takeover"],
            batch_size=65536,
            use_threads=False,
        ):
            success, label = b.columns
            require(
                success.null_count == 0 and label.null_count == 0,
                "missing source label",
            )
            n += b.num_rows
            yes += pc.sum(label).as_py()
            successful_yes += pc.sum(pc.and_(label, success)).as_py()
        require(
            n == f.metadata.num_rows == doc[k]["rows"]
            and yes == doc[k]["positive_annotations"],
            "source totals differ",
        )
        result[k] = {
            "rows": n,
            "source_positive": yes,
            "positive_and_successful": successful_yes,
            "primary": {},
        }
        for arm in ("country_only", "corroborated_context"):
            q = doc["measurements"][arm]["1"][k]
            require(
                all(type(q[j]) is int and q[j] >= 0 for j in C), "invalid confusion"
            )
            require(
                q["fn"] + q["tp"] == yes and q["tn"] + q["fp"] == n - yes,
                "confusion differs",
            )
            require(q["reviewed"] == q["tp"] + q["fp"], "review denominator differs")
            result[k]["primary"][arm] = {j: q[j] for j in C}
    return {
        "raw": result,
        "qualifier": "raw labels independently counted; score history and decisions not replayed",
        "population": "two disjoint public privacy-synthesized SSO shards, not private enterprise",
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("smd-root", "smd-report", "rba-report", "output"):
        p.add_argument("--" + k, type=Path, required=True)
    p.add_argument("--rba-sources", type=Path, nargs=2, required=True)
    a = p.parse_args()
    out = {
        "smd": smd(a.smd_root, a.smd_report),
        "rba": rba(a.rba_sources, a.rba_report),
        "promotion_eligible": False,
        "model_or_threshold_fit": False,
    }
    a.output.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
