"""Challenge component memorization. No test label selects a fold or method."""

import csv
import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime

import numpy as np

from scripts.genesis13_challenge import interval
from scripts.genesis13_longitudinal import (
    CACHE,
    DAYS,
    HISTORY,
    OLD,
    ROOT,
    extract,
    fit,
    grade,
    pinned_json,
    seconds,
)


def fold(name):
    return hashlib.sha256(name.encode()).digest()[0] % 4


def censor(examples, k):
    """Remove all labels and candidate rows for the held-out set of components."""
    return [
        (
            {s: f for s, f in a.items() if fold(s) != k},
            {s: f for s, f in b.items() if fold(s) != k},
            y,
        )
        for a, b, y in examples
        if fold(y) != k
    ]


def support(vectors):
    return {
        s: {k: v for k, v in values.items() if k.endswith("/present")}
        for s, values in vectors.items()
    }


def run():
    # Reuse only the pre-registered archives. Independently verify the original
    # prediction digest while projecting the data for the additional controls.
    original = json.loads((ROOT / "longitudinal.json").read_text())
    files = pinned_json(
        HISTORY, "7cd7c7b62c2f26db9c1b9dce9fba36b3a6834adb348ac866451e1df246a5104d"
    )["provenance"]["files"].copy()
    for name, digest in (
        (
            "manifest",
            "bdb75545d23318a6e1d769ffaa3ed31126dfc925d2d902234cd3a68f3035cce8",
        ),
        (
            "subsequent",
            "0713847b73818e36868eee3b23c351230c74579edf0f36d7fafcb1b5f8d08d61",
        ),
    ):
        for k, v in pinned_json(CACHE / (name + ".json"), digest).items():
            if "/metric/" in k:
                files[k] = v["parts"]["0"]
    result = {}
    for domain, days in DAYS.items():
        with (OLD / domain / "record.csv").open(encoding="utf8") as f:
            records = defaultdict(list)
            for row in csv.DictReader(f):
                ts = seconds(row["timestamp"])
                day = datetime.fromtimestamp(ts + 28800, UTC).strftime("%Y_%m_%d")
                records[day].append((ts, row["component"].strip(), row["reason"]))
        training = []
        days_test = []
        labels = []
        reasons = set()
        novel = novel_type = 0
        prior = []
        rows = []
        for day in sorted(records):
            times, names, faults = zip(*records[day], strict=True)
            for (a, b, base), label, kind in zip(
                extract(domain + "/telemetry/" + day, times, files),
                names,
                faults,
                strict=True,
            ):
                if day in days:
                    training.append((a, b, label))
                    reasons.add(kind)
                    continue
                if not prior:
                    local = fit(training)
                    monitor = fit([(x, support(v), y) for x, v, y in training])
                    unseen = [fit(censor(training, k)) for k in range(4)]
                    known = {y for _, _, y in training}
                # Label-independent ranking of every candidate, including
                # negatives. Each fold uses only other components for training.
                prior.append(base | local(a, b))
                rank = {}
                for k, model in enumerate(unseen):
                    order = model(a, b)["local_sensor"]
                    for i, s in enumerate(order):
                        if fold(s) == k:
                            rank[s] = i
                cold = sorted(rank, key=lambda s: (rank[s], s))
                # Destroy sensor values while preserving monitor availability.
                masked = monitor(a, support(b))["local_sensor"]
                rows.append({"excluded": cold, "support_only": masked})
                days_test.append(day)
                labels.append(label)
                novel += int(label not in known)
                novel_type += int(kind not in reasons)
            print(domain, day, flush=True)
        digest = hashlib.sha256(json.dumps(prior, sort_keys=True).encode()).hexdigest()
        if digest != original["domains"][domain]["predictions"]:
            raise ValueError("original predictions not reproduced")

        def hits(key, prior=prior, labels=labels):
            return np.array(
                [int(r[key][:1] == [l]) for r, l in zip(prior, labels, strict=True)]
            )

        gain = hits("local_sensor") - hits("local_family")
        days_test = np.array(days_test)
        paired = interval(
            [float(gain[days_test == d].mean()) for d in sorted(set(days_test))]
        )
        result[domain] = {
            "verified_predictions": digest,
            "unseen_components": novel,
            "unseen_reason": novel_type,
            "recovered": int((gain > 0).sum()),
            "lost": int((gain < 0).sum()),
            "day_macro_delta_ci": paired,
            "controls": {k: grade([r[k] for r in rows], labels) for k in rows[0]},
            "control_hash": hashlib.sha256(
                json.dumps(rows, sort_keys=True).encode()
            ).hexdigest(),
        }
    return result


if __name__ == "__main__":
    (ROOT / "identity.json").write_text(json.dumps(run(), indent=2) + "\n")
