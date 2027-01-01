"""Check that closure-binding cleanup preserves all frozen prediction receipts."""

from dataclasses import asdict
import hashlib
from importlib.machinery import SourceFileLoader
import importlib.util
import json
import sys
from pathlib import Path

from scripts.genesis20_temporal import matched_hypotheses
from scripts.genesis20_temporal_eval import systems
from scripts.genesis20_temporal_local import arbitrate

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/engineering/genesis_xx"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frozen(label, pin):
    path = DOC / "archive" / ("temporal_" + label + "_frozen.py.txt")
    if digest(path) != pin:
        raise ValueError("historical research source does not match immutable checksum")
    name = "opsblaze_historical_temporal_" + label
    loader = SourceFileLoader(name, str(path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


def evaluate():
    a = frozen("A", "79688df0207878b61578ee7982446b5530289988404173f3737f804023a534a0")
    b = frozen("B", "8521fb2010f47c42094d3e5a262a643f113784ba4d912530fc1c1df89c3935d2")
    b.matched_hypotheses = a.matched_hypotheses
    rows = {}
    for p in ("xix", "xviii"):
        for family, x, _ in systems(p):
            if p == "xviii" and family != "downstream_memory":
                continue
            pairs = [("A", a.matched_hypotheses, matched_hypotheses)]
            if p == "xix" and family == "overlap_missing":
                pairs.append(("B", b.arbitrate, arbitrate))
            for label, old, new in pairs:
                original = asdict(old(x))
                revised = asdict(new(x))
                scope = f"{p}_{label}"
                rec = rows.setdefault(
                    scope,
                    {
                        "n": 0,
                        "identical_full_receipts": 0,
                        "different_full_receipts": 0,
                    },
                )
                rec["n"] += 1
                if original == revised:
                    rec["identical_full_receipts"] += 1
                else:
                    rec["different_full_receipts"] += 1
    return {
        "scope": "Matched regression only. No new generalization claim.",
        "maintained_a_sha256": digest(ROOT / "scripts/genesis20_temporal.py"),
        "maintained_b_sha256": digest(ROOT / "scripts/genesis20_temporal_local.py"),
        "panels": rows,
    }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(
            "usage: python -m scripts.genesis20_temporal_compat RESULTS.json"
        )
    out = evaluate()
    Path(sys.argv[1]).write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    if any(c["different_full_receipts"] for c in out["panels"].values()):
        raise SystemExit("a prediction or evidence receipt differs")
