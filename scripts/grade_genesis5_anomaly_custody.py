"""Custodian: authenticated one-shot join and independent maximum event matching."""

import argparse
import csv
import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import maximum_bipartite_matching

from scripts.grade_genesis5_custody import V, calit, sha, write

PRED = "064c233d0dd3f1f2bfb5b7c844b68bf52b173f80a581c4ba06c844c47ba44506"
METHOD = "8bb13339f19e17ffd30a3df12eafb1f4c3cac4bacc18a136802468c587bd69e0"
JUDGE = "318e0117a71a7e3c1ddf009d521667806345543dfde3195612f4e6c8ba0ce0c6"
FEATURE = "342703683932b3b41536b7c2ab37818c4f3b06e222af4fd9113397fce5a0056e"


def run(custody, root, output):
    import scripts

    # A clean local checkout with the frozen research judge available to package resolution.
    scripts.__path__.append(str(root / "scripts"))
    from scripts import score_genesis5_anomaly as judge

    pred = output / "frozen.npz"
    receipt = output / "manifest.json"
    info = json.loads(receipt.read_bytes())
    if (
        sha(pred.read_bytes()) != PRED
        or sha(Path(judge.__file__).read_bytes()) != JUDGE
        or sha((root / "scripts/genesis5_anomaly.py").read_bytes()) != METHOD
        or info["inference_sha256"] != METHOD
        or info["predictions_sha256"] != PRED
        or FEATURE not in info.values()
    ):
        raise ValueError("phase or source digest mismatch")
    clocks, rows, datapin = calit(custody)
    with zipfile.ZipFile(custody / "calit.zip") as z:
        raw = z.read("CalIt2.events")
    events = []

    # Local archive-coordinate seconds, not an assertion that local timestamps were UTC.
    def tick(t):
        return int((t - datetime(1970, 1, 1)).total_seconds())

    for rec in filter(None, csv.reader(io.StringIO(raw.decode("ascii")))):
        date, start, end, *rest = rec
        if not rest:
            raise ValueError("incomplete event record")

        def parse(t):
            return tick(datetime.strptime(date + " " + t, "%m/%d/%y %H:%M:%S"))

        events.append((parse(start), parse(end)))
    clock = np.array([tick(t) for t in clocks[2688:]])
    events = np.array(events)
    out = judge.grade(pred, PRED, receipt, clock, events)
    ev = events[(events[:, 1] > clock[0]) & (events[:, 0] <= clock[-1])]
    with np.load(pred, allow_pickle=False) as a:
        for name, bits in zip(a["methods"], a["flags"].T, strict=True):
            starts = clock[bits & ~np.r_[False, bits[:-1]]]
            adj = (ev[:, 0, None] <= starts) & (starts < ev[:, 1, None])
            maxhits = int(
                (
                    maximum_bipartite_matching(csr_matrix(adj), perm_type="column") >= 0
                ).sum()
            )
            m = out["methods"][name]
            if (
                maxhits != m["hits"]
                or m["misses"] + maxhits != len(ev)
                or m["starts"] != len(starts)
            ):
                raise ValueError("independent maximum matching disagreement")
    out.update(
        predict_sha256=PRED,
        candidate_sha256=METHOD,
        judge_sha256=JUDGE,
        source_data_sha256=datapin,
        event_source_sha256=sha(raw),
        evaluated_arms=len(out["methods"]),
        declared_events=len(events),
        resource=info["method_costs"],
        grade="research-only" if out["screen_pass"] else "rejected",
        limitations="Seven chronological weeks on one building, scheduled events not system faults; calendar clock has no verified timezone offset and no DST correction. Procedurally blind under common OS.",
    )
    print(write(V / "w6_calit_held.json", out))
    primary = out["methods"]["phase_scan"]
    best = out["methods"][out["strongest_matched_event_f1"]]
    print(
        primary["hits"],
        primary["events"],
        primary["strict_event_f1"],
        primary["outside_starts"],
        out["strongest_matched_event_f1"],
        best["hits"],
        best["strict_event_f1"],
        out["gates"],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for a in ("custody", "root", "output"):
        p.add_argument(a, type=Path)
    a = p.parse_args()
    run(a.custody, a.root, a.output)
