"""Fresh stdlib families and independent controls for a frozen two-sided rule."""

import ast
import hashlib
import io
import ipaddress
import json
import random
import sys
import wave
import xml.etree.ElementTree as tree
from collections import Counter
from pathlib import Path

from backend.investigator.execution_path import path_window, rank_path_loss
from scripts.omega4_score import LAB, _simple, credit, digest, sources
from scripts.titan_path_switch import rank_switch

SEED = 2801744


def _audio(data):
    with wave.open(io.BytesIO(data)) as audio:
        return audio.getnframes()


def _inputs(i):
    with io.BytesIO() as stream:
        with wave.open(stream, "wb") as audio:
            audio.setparams((1, 1, 8000, 0, "NONE", "none"))
            audio.writeframes(bytes(i + 1))
        wav = stream.getvalue()
    return [
        (ipaddress.IPv4Address, "ipaddress", f"192.0.2.{i}", "192.0.2.256"),
        (ast.parse, "ast", f"n = {i}", "n = "),
        (_audio, "wave", wav, b"oops" + wav[4:]),
        (tree.fromstring, tree.__name__, f"<n>{i}</n>", "<n>"),
    ]


def _observe(rng, prefix, defect=None):
    spans, events, errors = [], [], set()
    rate = rng.uniform(0.4, 1.0)
    for i in range(48):
        trace = prefix + str(i)
        for parser, service, valid, invalid in _inputs(i):
            spans.append((trace, service, "", service, "read"))
            seen = set()

            def record(frame, event, arg, *, name=service, sites=seen):
                if frame.f_globals.get("__name__") != name:
                    return None
                if event == "line":
                    sites.add(str(frame.f_lineno))
                return record

            data = invalid if service == defect and rng.random() < rate else valid
            previous = sys.gettrace()
            try:
                sys.settrace(record)
                parser(data)
            except (ValueError, SyntaxError, wave.Error, tree.ParseError):
                errors.add(service)
            finally:
                sys.settrace(previous)
            events.extend((trace, service, service, site) for site in sorted(seen))
    return spans, events, errors


def main():
    groups, records = {}, []
    for i in range(128):
        rng = random.Random(SEED + i)
        service = _inputs(0)[i % 4][1]
        group = service if i < 64 else "stable" if i < 96 else "selective"
        truth = service if i < 64 else None
        spans, sites, old_errors = _observe(rng, "old")
        current, live, errors = _observe(rng, "new", truth)
        if group == "selective":
            freq = Counter(r[-1] for r in sites if r[2] == service)
            muted = rng.choice(
                sorted(k for k, n in freq.items() if n == max(freq.values()))
            )
            live = [r for r in live if r[2:] != (service, muted)]
        a, b = path_window(spans, sites), path_window(current, live)
        results = {
            "operation": _simple(a, b, "operation"),
            "loss": rank_path_loss(a, b),
            "switch": rank_switch(a, b),
        }
        assert not old_errors and errors == (set() if truth is None else {truth})
        counts = groups.setdefault(group, Counter())
        counts["n"] += 1
        for name, rank in results.items():
            counts[name + "_decisions"] += int(bool(rank))
            counts[name + "_hits"] += credit(rank, truth)
        records.append((digest([spans, sites, current, live]), digest(results)))
    hashes = sources()
    for file in (Path(__file__), Path("scripts/titan_path_switch.py")):
        hashes[file.name] = hashlib.sha256(
            file.read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest()
    result = {
        "sources": hashes,
        "python": sys.version.split()[0],
        "manifest": digest(records),
        "groups": groups,
    }
    LAB.mkdir(exist_ok=True, parents=True)
    (LAB / "holdout.json").write_text(json.dumps(result, indent=2) + "\n")
    print(groups)


if __name__ == "__main__":
    main()
