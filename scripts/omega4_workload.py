"""Offline, executed SQLite workload. The private fault assignment stays with the grader."""

from __future__ import annotations

import random
import sqlite3
from contextlib import closing

# Number of distinct topologies per stratum. No pilot runs on these seeds.
STRATA = (
    "constraint",
    "missing_table",
    "mixed_routes",
    "lossy",
    "traffic",
    "collector",
)


def execute(seed, stratum):
    """Return two observation windows and the actual originating service, if any."""
    rng = random.Random(seed)
    services = [f"s{i}" for i in range(rng.randint(5, 11))]
    rng.shuffle(services)
    children = {s: [] for s in services}
    for i, s in enumerate(services[1:], 1):
        children[rng.choice(services[:i])].append(s)
    target = rng.choice(services)
    stage = rng.randrange(3)
    rate = rng.uniform(0.4, 1.0)
    control = stratum in ("traffic", "collector")
    fired = 0

    def run(db, incident):
        nonlocal fired
        spans, events = [], []
        shift = incident and stratum in ("mixed_routes", "traffic", "collector")
        loss = 0.15 if incident and stratum == "lossy" else 0.015

        def call(service, parent):
            nonlocal fired
            key = str(len(spans))
            route = "book" if rng.random() < (0.15 if shift else 0.85) else "quote"
            spans.append((trace, key, parent, service, route))

            def log(site):
                if rng.random() >= loss and not (
                    incident and stratum == "collector" and service == target
                ):
                    events.append((trace, key, service, site))

            def write(index):
                nonlocal fired
                fail = (
                    incident
                    and not control
                    and service == target
                    and index == stage
                    and rng.random() < rate
                )
                try:
                    if fail and stratum == "missing_table":
                        db.execute("INSERT INTO unavailable VALUES (1)")
                    else:
                        db.execute(
                            "INSERT INTO booking VALUES (?)", (-1 if fail else 1,)
                        )
                except sqlite3.DatabaseError:
                    fired += 1
                    raise

            log("entry")
            write(0)
            log(route)
            for child in children[service]:
                if rng.random() < 0.9:
                    call(child, key)
            write(1)
            log("invoice")
            write(2)
            log("exit")

        for request in range(96):
            trace = str(request + 96 * incident)
            start = str(len(spans))
            entry = services[0] if rng.random() < 0.8 else rng.choice(services)
            try:
                call(entry, "")
            except sqlite3.DatabaseError:
                # An outer handler observes the exception after the stack unwinds.
                if not (stratum == "collector" and target == entry):
                    events.append((trace, start, entry, "error"))
            # Independent business rejections also produce errors on healthy traffic.
            if rng.random() < 0.05 and not (
                incident and stratum == "collector" and target == entry
            ):
                events.append((trace, start, entry, "error"))
        return spans, events

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE booking (seats INTEGER CHECK (seats > 0))")
        before = run(db, False)
        after = run(db, True)
    if not control and not fired:
        raise RuntimeError("unexercised intervention")
    return before, after, None if control else target, fired
