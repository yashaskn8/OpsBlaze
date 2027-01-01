"""Same-information joint symmetric PSD refinement developer replay."""

import hashlib
import json
import time
from collections import defaultdict
from pathlib import Path

from scripts.genesis21_moment_eval import controls
from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis22_orthant_eval import score, width
from scripts.genesis24_joint_moment_bounds import identify as joint


def evaluate(count=12):
    p = Path("docs/engineering/genesis_xxiv/joint_dev.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = defaultdict(list)
    for key, S, r, E, e, truth in controls(count=count):
        input_record = {
            "S": S.tolist(),
            "r": r.tolist(),
            "E": E.tolist(),
            "e": e.tolist(),
            "truth": truth.tolist(),
        }
        row = {
            "input_and_oracle_sha256": hashlib.sha256(
                json.dumps(input_record, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        }
        for name, fn in [("orthants", orthants), ("joint", joint)]:
            t = time.process_time()
            out = fn(S, r, E, e, margin=0.1)
            row[name] = {
                "score": score(out.intervals, truth),
                "total_width": width(out.intervals),
                "bounds_sha256": hashlib.sha256(
                    json.dumps(out.intervals, separators=(",", ":")).encode()
                ).hexdigest(),
                "cpu_s": time.process_time() - t,
            }
        rows[key].append(row)
        head = {
            "planned_per_stratum": count,
            "counts": {k: len(rr) for k, rr in rows.items()},
            "totals": {
                name: {
                    m: sum(row[name]["score"][m] for rr in rows.values() for row in rr)
                    for m in ("correct", "wrong", "undetermined", "bounded", "excluded")
                }
                for name in ("orthants", "joint")
            },
        }
        blocks = [
            f"    {json.dumps(k)}: [\n"
            + ",\n".join("      " + json.dumps(r, separators=(",", ":")) for r in rr)
            + "\n    ]"
            for k, rr in rows.items()
        ]
        p.write_text(
            json.dumps(head, indent=2)[:-2]
            + ',\n  "rows": {\n'
            + ",\n".join(blocks)
            + "\n  }\n}\n"
        )
        if len(rows[key]) % 4 == 0:
            print(key, len(rows[key]), head["totals"], flush=True)


if __name__ == "__main__":
    evaluate()
