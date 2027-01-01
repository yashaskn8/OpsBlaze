"""Same-information developer replay of coupled symmetric moment bounds."""

import hashlib
import json
import time
from collections import defaultdict
from pathlib import Path

from scripts.genesis21_moment_eval import controls, scalar_bound
from scripts.genesis21_moment_bounds import identify as componentwise
from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis22_orthant_eval import score, width
from scripts.genesis24_symmetric_bounds import identify as symmetric


def evaluate(count=12):
    rows = defaultdict(list)
    p = Path("docs/engineering/genesis_xxiv/symmetric_dev.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    for name, S, r, E, e, truth in controls(count=count):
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
        for tag, fn in [
            ("uniform", scalar_bound),
            ("componentwise", componentwise),
            ("orthants", orthants),
            ("symmetric", symmetric),
        ]:
            start = time.process_time()
            outcome = (
                fn(S, r, E, e)
                if tag == "uniform"
                else fn(S, r, E, e, margin=0.1).intervals
            )
            row[tag] = {
                "score": score(outcome, truth),
                "total_width": width(outcome),
                "bounds_sha256": hashlib.sha256(
                    json.dumps(outcome, separators=(",", ":")).encode()
                ).hexdigest(),
                "cpu_s": time.process_time() - start,
            }
        rows[name].append(row)
        head = {
            "planned_per_stratum": count,
            "counts": {k: len(v) for k, v in rows.items()},
            "totals": {
                tag: {
                    metric: sum(
                        r[tag]["score"][metric] for rr in rows.values() for r in rr
                    )
                    for metric in (
                        "correct",
                        "wrong",
                        "undetermined",
                        "bounded",
                        "excluded",
                    )
                }
                for tag in ("uniform", "componentwise", "orthants", "symmetric")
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
        if len(rows[name]) % 4 == 0:
            print(name, len(rows[name]), head["totals"], flush=True)


if __name__ == "__main__":
    evaluate()
