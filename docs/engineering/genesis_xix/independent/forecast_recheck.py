"""Independent chronology and episode oracle for OpsBlaze's held-out drive panel.

Wrap the frozen replay, without altering training, model, cutoffs or final arithmetic.
Requires the same local trusted public data and versions as that replay.
Only aggregate results are written; no drive identifiers or fitted models leave memory.
"""

import argparse
import json
from pathlib import Path
import sys
import numpy as np


def check(data, pop, scores, cutoffs, official):
    horizon = 3
    day, serial, model, flag = [
        np.asarray(data[k]) for k in ("day", "sn", "model", "failure")
    ]
    # Distinguish contiguous model epochs even when a serial's model changes back.
    starts = np.r_[True, (serial[1:] != serial[:-1]) | (model[1:] != model[:-1])]
    cohort = np.cumsum(starts, dtype=np.int32) - 1
    counts = len(day)
    first = np.full(int(cohort.max()) + 1, 32767, dtype=np.int16)
    # Discover first events from raw labels, not the incumbent's event array.
    ev = np.flatnonzero(flag == 1)
    np.minimum.at(first, cohort[ev], day[ev])
    eligible = (day < data["days"] - horizon) & (day < first[cohort])
    orig = np.flatnonzero(eligible)
    if not np.array_equal(orig, pop["rows"]):
        raise ValueError("forecast-origin discrepancy")
    event_day = first[cohort[orig]]
    positive = (event_day - day[orig]) <= horizon
    # A verified negative has every required consecutive calendar date within epoch.
    full = np.ones(len(orig), dtype=bool)
    for k in (1, 2, 3):
        after = np.minimum(orig + k, counts - 1)
        full &= (cohort[after] == cohort[orig]) & (day[after] == day[orig] + k)
    label = np.select([positive, full], [1, 0], default=-1)
    if not np.array_equal(label, pop["target"]):
        raise ValueError("forecast label discrepancy")
    ids = cohort[orig]
    dates = day[orig]
    all_events = int(np.sum(first < 32767))
    if all_events != len(pop["events"]):
        raise ValueError("event denominator discrepancy")
    out = {}
    for modelkey, score in scores.items():
        # Prespecified primary 1 false alert per thousand verified healthy rows, not retuned.
        threshold = cutoffs[modelkey]["thresholds"]["1.0"]
        chosen = np.flatnonzero(score > threshold)
        issued = []
        prev_id = prev_day = eligible_after = None
        for j in chosen:
            who, when = int(ids[j]), int(dates[j])
            same = who == prev_id
            if not same:
                eligible_after = None
            consecutive = same and when == prev_day + 1
            if not consecutive and (eligible_after is None or when >= eligible_after):
                issued.append(j)
                eligible_after = when + horizon
            prev_id, prev_day = who, when
        issued = np.asarray(issued, dtype=int)
        hits = len(set(ids[issued[label[issued] == 1]].tolist()))
        q = dict(
            row_alerts=len(chosen),
            known_false_rows=int(np.count_nonzero(label[chosen] == 0)),
            episode_alerts=len(issued),
            known_false_episodes=int(np.count_nonzero(label[issued] == 0)),
            unresolved_episodes=int(np.count_nonzero(label[issued] < 0)),
            episode_hits=hits,
        )
        matched = official["groups"]["all"]["methods"][modelkey]["budgets"]["1.0"]
        if any(v != matched[key] for key, v in q.items()):
            raise ValueError("issued-episode discrepancy: " + modelkey)
        out[modelkey] = q
    return dict(
        rows_checked=counts,
        origins_checked=len(orig),
        verified_negative=int(np.sum(label == 0)),
        censored=int(np.sum(label < 0)),
        positive=int(np.sum(label == 1)),
        eligible_events=len(np.unique(ids[positive])),
        observed_first_events=all_events,
        methods=out,
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, type=Path)
    ap.add_argument("--cache", required=True, type=Path)
    ap.add_argument("--receipts", required=True, type=Path)
    ap.add_argument("--freeze", required=True)
    ap.add_argument("--output", required=True, type=Path)
    args = ap.parse_args()
    sys.path.insert(0, str(args.repo.resolve()))
    from scripts import genesis19_backblaze_replay as replay
    from scripts import genesis19_backblaze_trial as trial

    original = trial.ev

    def score(data, pop, models, scores, cuts, prior):
        v = original(data, pop, models, scores, cuts, prior)
        checked = check(data, pop, scores, cuts, v)
        args.output.write_text(
            json.dumps(
                dict(
                    freeze_sha256=args.freeze,
                    quantification="independent_alternative_calendar_and_episode_oracle",
                    **checked,
                ),
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return v

    trial.ev = score
    replay.replay(args.cache, args.receipts, args.freeze, "final")


if __name__ == "__main__":
    main()
