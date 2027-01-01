"""Construction-disjoint stress test. Observe executed stdlib lines, never exception text."""

import configparser
import gzip
import hashlib
import json
import random
import sys
import tomllib
from collections import Counter, defaultdict
from pathlib import Path

from backend.investigator.execution_path import path_window
from scripts.omega4_score import LAB, credit, digest, predict, sources

PARSERS = (
    gzip.decompress,
    json.loads,
    tomllib.loads,
    configparser.ConfigParser.read_string,
)
SEED = 790125561


def _encode(i, defect):
    # One broken layer. Re-encode all outer envelopes normally.
    ini = f"[run]\nstatus = {i}\n" if defect != 3 else "status = 1"
    toml = "payload=" + json.dumps(ini) if defect != 2 else "payload="
    text = json.dumps(toml) if defect != 1 else '"unterminated'
    data = gzip.compress(text.encode(), mtime=0)
    return data if defect != 0 else data[:-6]


def _observe(rng, prefix, defect, rate):
    spans, sites, failures = [], [], Counter()
    for i in range(48):
        trace = prefix + str(i)
        payload = _encode(i, defect if rng.random() < rate else None)
        for idx, parser in enumerate(PARSERS):
            service = str(idx)
            spans.append((trace, service, "", service, "parse"))
            module = parser.__module__
            executed = set()

            def observe(frame, event, arg, *, owner=module, seen=executed):
                if frame.f_globals.get("__name__") != owner:
                    return None
                if event == "line":
                    seen.add(str(frame.f_lineno))
                return observe

            previous = sys.gettrace()
            try:
                sys.settrace(observe)
                if idx == 3:
                    configparser.ConfigParser().read_string(payload)
                else:
                    payload = parser(payload)
            except (EOFError, ValueError, configparser.Error):
                failures[service] += 1
                break
            finally:
                sys.settrace(previous)
                sites.extend(
                    (trace, service, service, line) for line in sorted(executed)
                )
            if idx == 2:
                payload = payload["payload"]
    return spans, sites, failures


def main():
    counts = defaultdict(Counter)
    records = []
    for i in range(128):
        rng = random.Random(SEED + i)
        group = (
            "truncation",
            "syntax",
            "syntax",
            "syntax",
            "stable",
            "selective_loss",
            "stable",
            "selective_loss",
        )[i % 8]
        defect = i % 8 if i % 8 < 4 else None
        before, sites, old_errors = _observe(rng, "old", None, 0)
        after, live, errors = _observe(rng, "new", defect, rng.uniform(0.4, 1.0))
        if group == "selective_loss":
            service = str((i // 8) % 4)
            common = Counter(k for _, _, s, k in sites if s == service)
            muted = rng.choice(sorted(k for k, n in common.items() if n == 48))
            live = [r for r in live if r[2:] != (service, muted)]
        ranks = predict(path_window(before, sites), path_window(after, live))
        assert not old_errors and set(errors) == (
            set() if defect is None else {str(defect)}
        )
        truth = next(iter(errors), None)
        scores = counts[group]
        scores["n"] += 1
        for mode in ("service", "operation", "path"):
            scores[mode + "_decisions"] += int(bool(ranks[mode]))
            scores[mode + "_hits"] += credit(ranks[mode], truth)
        records.append([digest([before, sites, after, live]), digest(ranks)])
    report = {
        "sources": sources(),
        "lab": hashlib.sha256(
            Path(__file__).read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest(),
        "python": sys.version.split()[0],
        "by_group": counts,
        "manifest": digest(records),
    }
    LAB.mkdir(parents=True, exist_ok=True)
    (LAB / "transfer.json").write_text(json.dumps(report, indent=2) + "\n")
    print(dict(counts))


if __name__ == "__main__":
    main()
