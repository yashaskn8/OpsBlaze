"""Single-process operational controls. Do not pass the generator config to rankers."""

import random
import sqlite3
from contextlib import closing
from decimal import Decimal, InvalidOperation
from uuid import UUID

from backend import telemetry
from scripts.omega5_workload import _rows

SEED = 361925814
REPEATS = 40
SIZE = 72
FAULTS = (
    "cleanup",
    "suppressed",
    "explicit",
    "propagate",
    "recovered",
    "handler_fault",
    "nested",
    "unrelated_suppression",
    "detached",
    "implicit",
)
CONTROLS = ("stable", "noise")
ERRORS = (sqlite3.IntegrityError, InvalidOperation, ValueError)


def _execute(db, kind, invalid):
    if kind == 0:
        db.execute("INSERT INTO observations VALUES (?)", (-1 if invalid else 1,))
    elif kind == 1:
        Decimal("bad" if invalid else "1.23")
    else:
        UUID("invalid" if invalid else "0" * 32)


def _pair(db, names, mechanism, fail, kind):
    # Match normal call opportunities even if a cleanup runs after an exception.
    if mechanism in ("cleanup", "stable", "noise"):
        try:
            _execute(db, kind, mechanism == "cleanup" and fail)
        finally:
            try:
                with telemetry.trace_operation(names[0]):
                    _execute(db, (kind + 1) % 3, fail)
            except ERRORS:
                pass
        return
    try:
        with telemetry.trace_operation(names[0]):
            _execute(db, kind, fail)
    except ERRORS as exc:
        if mechanism == "propagate":
            raise
        if mechanism == "explicit":
            raise RuntimeError from exc
        if mechanism == "suppressed":
            raise RuntimeError from None
        if mechanism == "nested":
            try:
                raise LookupError from None
            except LookupError as middle:
                raise RuntimeError from middle
        if mechanism == "implicit":
            raise RuntimeError
        if mechanism in ("handler_fault", "unrelated_suppression"):
            # The child was recoverable. A separate invalid operation breaks recovery.
            try:
                _execute(db, (kind + 1) % 3, True)
            except ERRORS:
                if mechanism == "unrelated_suppression":
                    raise RuntimeError from None
                raise
    if fail:
        if mechanism == "detached":
            raise RuntimeError from None
        if mechanism != "recovered":
            raise AssertionError("unexpected recovery")
        _execute(db, (kind + 1) % 3, True)


def trial(collector, group, seed):
    rng = random.Random(seed)
    names = rng.sample(sorted(telemetry.OPERATIONS), 10)
    depth = rng.randint(1, 4)
    kind = rng.randrange(3)
    parent_fault = group in (
        "cleanup",
        "recovered",
        "handler_fault",
        "unrelated_suppression",
    )
    target = None if group in CONTROLS else names[depth - int(parent_fault)]
    rate = rng.uniform(0.32, 0.69)
    windows = []

    def visit(level, bad, noisy):
        with telemetry.trace_operation(names[level]):
            # Correlated sibling failures can occur before and after the main call.
            if level == 0:
                auxiliary(names[-1], noisy)
            try:
                if level + 1 < depth:
                    visit(level + 1, bad, noisy)
                else:
                    _pair(db, names[depth:], group, bad, kind)
            finally:
                if level == depth - 1:
                    auxiliary(names[-2], noisy)

    def auxiliary(name, bad):
        try:
            with telemetry.trace_operation(name):
                _execute(db, (kind + 2) % 3, bad)
        except ERRORS:
            pass

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE observations (value INTEGER CHECK(value > 0))")
        for post in (False, True):
            escaped = 0
            for _ in range(SIZE):
                bad = post and group != "stable" and rng.random() < rate
                noisy = rng.random() < (0.91 if bad else 0.09)
                try:
                    visit(0, bad, noisy)
                except (*ERRORS, RuntimeError):
                    if not bad or target is None:
                        raise
                    escaped += 1
            if bool(escaped) != (post and target is not None):
                raise ValueError("unexercised intervention")
            windows.append(_rows(collector, rng, "new" if post else "old", False))
    return windows, target
