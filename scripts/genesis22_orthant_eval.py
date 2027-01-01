"""Same-information outer enclosure comparison on disclosed population moments."""

import hashlib
import json
from collections import defaultdict
from pathlib import Path

from scripts.genesis21_moment_bounds import identify as componentwise
from scripts.genesis21_moment_eval import controls, scalar_bound
from scripts.genesis22_orthant_bounds import identify as orthants


def score(intervals, truth, margin=0.1):
    correct = wrong = unresolved = bounded = excluded = 0
    for (lo, hi), value in zip(intervals, truth, strict=True):
        if lo is not None and value < lo or hi is not None and value > hi:
            excluded += 1
        bounded += int(lo is not None and hi is not None)
        cls = (
            1
            if lo is not None and lo > margin
            else -1
            if hi is not None and hi < -margin
            else 0
            if lo is not None and hi is not None and lo >= -margin and hi <= margin
            else None
        )
        label = 1 if value > margin else -1 if value < -margin else 0
        if cls is None:
            unresolved += 1
        elif cls == label:
            correct += 1
        else:
            wrong += 1
    return {
        "correct": correct,
        "wrong": wrong,
        "undetermined": unresolved,
        "bounded": bounded,
        "excluded": excluded,
    }


def width(intervals):
    return (
        sum(hi - lo for lo, hi in intervals)
        if all(lo is not None and hi is not None for lo, hi in intervals)
        else None
    )


def evaluate(count=80):
    p = Path("docs/engineering/genesis_xxii/orthant_dev.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = defaultdict(list)
    for name, S, r, E, e, truth in controls(count=count):
        old = componentwise(S, r, E, e, margin=0.1)
        new = orthants(S, r, E, e, margin=0.1)
        scalar = scalar_bound(S, r, E, e)
        input_record = {
            "S": S.tolist(),
            "r": r.tolist(),
            "E": E.tolist(),
            "e": e.tolist(),
            "truth": truth.tolist(),
        }
        records = {
            "input_and_oracle_sha256": hashlib.sha256(
                json.dumps(input_record, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        }
        for tag, bounds in [
            ("uniform", scalar),
            ("componentwise", old.intervals),
            ("orthants", new.intervals),
        ]:
            records[tag] = {
                "score": score(bounds, truth),
                "total_width": width(bounds),
                "bounds_sha256": hashlib.sha256(
                    json.dumps(bounds, separators=(",", ":")).encode()
                ).hexdigest(),
            }
        rows[name].append(records)
        if len(rows[name]) % 10 == 0 or len(rows[name]) == count:
            summary = {
                g: {
                    tag: {
                        metric: sum(v[tag]["score"][metric] for v in rr)
                        for metric in rr[0][tag]["score"]
                    }
                    for tag in ("uniform", "componentwise", "orthants")
                }
                for g, rr in rows.items()
            }
            head = {
                "counts": {g: len(rr) for g, rr in rows.items()},
                "summary": summary,
            }
            blocks = [
                f"    {json.dumps(k)}: [\n"
                + ",\n".join(
                    "      " + json.dumps(row, separators=(",", ":")) for row in rr
                )
                + "\n    ]"
                for k, rr in rows.items()
            ]
            p.write_text(
                json.dumps(head, indent=2)[:-2]
                + ',\n  "rows": {\n'
                + ",\n".join(blocks)
                + "\n  }\n}\n"
            )
            print(name, len(rows[name]), summary[name], flush=True)
    return p


if __name__ == "__main__":
    evaluate()
