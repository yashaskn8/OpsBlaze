"""Matched replay: never sends a label, fixture, or hidden channel into inference."""

import hashlib
import json
import time
from collections import defaultdict
from pathlib import Path

from scripts.genesis18_hidden_guard import controls
from scripts.genesis18_innovation import DOC, fresh, innovations
from scripts.genesis20_spectral_graph import infer


def serialize(report):
    """One line per synthetic case, including full predictions."""
    header = {k: v for k, v in report.items() if k != "rows"}
    groups = []
    for group, cases in report["rows"].items():
        compact = ",\n".join(
            "      " + json.dumps(c, separators=(",", ":")) for c in cases
        )
        groups.append("    " + json.dumps(group) + ": [\n" + compact + "\n    ]")
    return (
        json.dumps(header, indent=2)[:-2]
        + ',\n  "rows": {\n'
        + ",\n".join(groups)
        + "\n  }\n}\n"
    )


def evaluate():
    config = lambda filename: json.loads((DOC / filename).read_text())["seed"]
    panels = defaultdict(list)
    p = Path("docs/engineering/genesis_xx/spectral_dev.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256(
        Path("scripts/genesis20_spectral_graph.py").read_bytes()
    ).hexdigest()

    def score(family, x, truth):
        row = {"input_sha256": hashlib.sha256(x.tobytes()).hexdigest()}
        for name, method in [("xviii", innovations), ("spectral", infer)]:
            start = time.monotonic()
            pred = method(x)
            row[name] = {
                "exact": pred == truth,
                "extra": len(pred - truth),
                "missed": len(truth - pred),
                "s": time.monotonic() - start,
                "pred": sorted(pred),
            }
        panels[family].append(row)
        sums = {
            g: {
                k: {m: sum(r[k][m] for r in v) for m in ("exact", "extra", "missed")}
                for k in ("xviii", "spectral")
            }
            for g, v in panels.items()
        }
        p.write_text(
            serialize(
                {
                    "candidate_sha256": h,
                    "scope": "exposed controls; graph estimates, not certificates",
                    "totals": sums,
                    "rows": panels,
                }
            )
        )
        if len(panels[family]) % 8 == 0:
            print(family, len(panels[family]), sums[family], flush=True)

    for g, x, e in fresh(config("innovation_protocol.json")):
        if g == "hidden":
            score("historical_hidden", x, e)
    for g, x, e, _ in controls(config("hidden_guard_protocol.json")):
        score(g, x, e)


if __name__ == "__main__":
    evaluate()
