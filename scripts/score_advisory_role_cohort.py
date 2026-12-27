"""Offline applicability oracle; Poetry's independent PEP440 implementation, publisher events only."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

STATES = {"affected", "not_affected", "unknown"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def oracle(version, ranges, explicit):
    from poetry.core.constraints.version import Version

    try:
        v = Version.parse(version)
    except ValueError:
        return "unknown"
    unsupported = False
    for e in explicit:
        try:
            if Version.parse(e) == v:
                return "affected"
        except ValueError:
            unsupported = True
    for r in ranges:
        if r.get("type") != "ECOSYSTEM":
            unsupported = True
            continue
        state = False
        try:
            for e in r["events"]:
                if len(e) != 1:
                    raise ValueError("ambiguous publisher event")
                key, text = next(iter(e.items()))
                if key == "introduced":
                    if text == "0" or v >= Version.parse(text):
                        state = True
                elif key == "fixed":
                    if v >= Version.parse(text):
                        state = False
                elif key == "last_affected":
                    if v > Version.parse(text):
                        state = False
                else:
                    raise ValueError("not a supported official semantics")
        except ValueError:
            unsupported = True
            continue
        if state:
            return "affected"
    return "unknown" if unsupported or not (explicit or ranges) else "not_affected"


def metrics(pairs):
    c = Counter(pairs)
    tp = c["affected", "affected"]
    tn = c["not_affected", "not_affected"]
    fp = c["not_affected", "affected"]
    fn = c["affected", "not_affected"]
    up = c["affected", "unknown"]
    un = c["not_affected", "unknown"]
    n = len(pairs)

    def ratio(x, y):
        return x / y if y else None

    return {
        "n": n,
        "tp": tp,
        "tn": tn,
        "fp": fp,
        "fn": fn,
        "abstain_positive": up,
        "abstain_negative": un,
        "unknown_truth": sum(z for (t, _), z in c.items() if t == "unknown"),
        "positive_truth": tp + fn + up,
        "negative_truth": tn + fp + un,
        "nonabstained_on_known": tp + tn + fp + fn,
        "decision_coverage_on_known": ratio(
            tp + tn + fp + fn, tp + tn + fp + fn + up + un
        ),
        "accuracy_among_known_decisions": ratio(tp + tn, tp + tn + fp + fn),
        "confirmed_precision": ratio(tp, tp + fp),
        "selective_sensitivity": ratio(tp, tp + fn),
        "selective_specificity": ratio(tn, tn + fp),
        "fraction_all_known_positives_detected": ratio(tp, tp + fn + up),
    }


def adjudicate(folder, kind, inc, cur, ib, cb, oracle_dir):
    ledger = json.loads((folder / "ledger.json").read_bytes())
    inp_raw = (folder / (kind + ".json")).read_bytes()
    keys = {r["case_id"] for r in json.loads(inp_raw)["cases"]}
    if not keys or keys != {k for k, v in ledger.items() if v["kind"] == kind}:
        raise ValueError("source ledger changed")
    data = {}
    for name, p, pin in (("incumbent", inc, ib), ("candidate", cur, cb)):
        raw = p.read_bytes()
        if sha(raw) != pin:
            raise ValueError("predictions changed before truth adjudication")
        out = json.loads(raw)
        if out.get("arm") != name or out["input_sha256"] != sha(inp_raw):
            raise ValueError("arm or manifest mismatch")
        rows = out["predictions"]
        if len(rows) != len(keys) or {r["case_id"] for r in rows} != keys:
            raise ValueError("incomplete or duplicate predictions")
        if any(
            r["effect_authorized"] is not False
            or any(r[a] not in STATES for a in ("role01", "role07"))
            for r in rows
        ):
            raise ValueError("invalid output or unauthorized effects")
        data[name] = {r["case_id"]: r for r in rows}
    truth = {}
    for k in keys:
        r = ledger[k]
        raw = (oracle_dir / r["source_file"]).read_bytes()
        if sha(raw) != r["source_sha256"]:
            raise ValueError("official publisher archived bytes changed")
        # Decode the official record itself; never treat the extraction ledger as truth.
        pub = json.loads(raw)
        records = [
            x
            for x in pub.get("affected", [])
            if x.get("package", {}).get("ecosystem") == "PyPI"
            and re.sub(r"[-._]+", "-", x["package"]["name"]).lower() == r["pkg"]
        ]
        ranges = [v for rec in records for v in rec.get("ranges", [])]
        explicit = sorted({v for rec in records for v in rec.get("versions", [])})
        if not records or r["raw_ranges"] != ranges or r["raw_explicit"] != explicit:
            raise ValueError("ledger no longer matches official publisher rules")
        truth[k] = oracle(r["version"], ranges, explicit)
    groups = {"all_snapshots": sorted(keys)}
    seen = set()
    unique = []
    for k in sorted(keys):
        r = ledger[k]
        ident = r["source_sha256"], r["pkg"], r["version"]
        if ident not in seen:
            seen.add(ident)
            unique.append(k)
    groups["unique_advisory_package_version"] = unique
    scores = {}
    for label, ids in groups.items():
        scores[label] = {
            n: {
                role: metrics([(truth[k], ds[k][role]) for k in ids])
                for role in ("role01", "role07")
            }
            for n, ds in data.items()
        }
        for role in ("role01", "role07"):
            common = [
                k
                for k in ids
                if truth[k] != "unknown"
                and all(data[a][k][role] != "unknown" for a in data)
            ]
            scores[label][role + "_common_decision_count"] = len(common)
            scores[label][role + "_common_paired_wins_losses"] = [
                sum(
                    data["incumbent"][k][role] != truth[k]
                    and data["candidate"][k][role] == truth[k]
                    for k in common
                ),
                sum(
                    data["incumbent"][k][role] == truth[k]
                    and data["candidate"][k][role] != truth[k]
                    for k in common
                ),
            ]
    return {
        "kind": kind,
        "source_ledger_sha256": sha((folder / "ledger.json").read_bytes()),
        "manifest_sha256": sha(inp_raw),
        "incumbent_sha256": ib,
        "candidate_sha256": cb,
        "oracle": "poetry-core 2.5.0 Version + independent event transition sweep against original public advisory endpoints; candidate uses a separately implemented standard version comparator. This is applicability to published ranges, not field incident truth.",
        "scores": scores,
        "authority_effects": False,
        "external_production_acceptance": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("kind", choices=("locked", "historical"))
    p.add_argument("inc", type=Path)
    p.add_argument("cur", type=Path)
    p.add_argument("ib")
    p.add_argument("cb")
    p.add_argument("oracle_repo", type=Path)
    a = p.parse_args()
    print(
        json.dumps(
            adjudicate(a.folder, a.kind, a.inc, a.cur, a.ib, a.cb, a.oracle_repo),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )
