"""Synthetic, pure parser compositions with a separate input-substitution grader."""

import binascii
import random
import struct
import zlib
from contextlib import nullcontext

from backend import telemetry
from scripts.omega5_workload import _rows

SEED = 817639540
N = 32
SIZE = 72
FAULTS = (
    "defer",
    "implicit",
    "defer_plain",
    "via_helper",
    "direct",
    "explicit",
    "recovered",
    "during_handler",
    "cleanup",
    "secondary",
    "twin_source",
    "twin_parent",
)
CONTROLS = ("stable", "noise")
DECODERS = (
    (binascii.unhexlify, b"736b79", b"73?"),
    (bytes.decode, b"sky", b"\xff"),
    (zlib.decompress, zlib.compress(b"sky"), b"bad"),
    (struct.Struct(">I").unpack, b"okay", b"no"),
)
BAD = (binascii.Error, UnicodeError, zlib.error, struct.error)


def _translate():
    raise RuntimeError


def _execute(read, data, policy, roles, scope):
    payload, validation, noise = data
    outer, source, background = roles
    delayed = False
    try:
        with scope(outer):
            try:
                try:
                    with scope(source):
                        read(payload)
                except BAD as error:
                    if policy == "direct":
                        raise
                    if policy == "explicit":
                        raise RuntimeError from error
                    if policy == "implicit":
                        raise RuntimeError
                    if policy == "via_helper":
                        _translate()
                    if policy == "during_handler":
                        int(validation)
                    if policy == "secondary":
                        try:
                            int(validation)
                        except ValueError:
                            raise RuntimeError from None
                    delayed = policy in ("defer", "defer_plain", "twin_source")
                if policy in ("twin_source", "twin_parent"):
                    if delayed or not validation:
                        raise RuntimeError from None
                else:
                    int(validation)
                    if delayed:
                        if policy == "defer_plain":
                            raise RuntimeError
                        raise RuntimeError from None
            finally:
                try:
                    with scope(background):
                        int(noise)
                except ValueError:
                    pass
    except (*BAD, ValueError, RuntimeError):
        return False
    return True


def trial(collector, group, index):
    # Counterexample twins share all observable inputs apart from the timing
    # of real operations. They require different repairs.
    population = "twin_source" if group == "twin_parent" else group
    rng = random.Random(SEED + (FAULTS + CONTROLS).index(population) * N + index)
    read, valid, invalid = DECODERS[index % len(DECODERS)]
    roles = rng.sample(sorted(telemetry.OPERATIONS), 3)
    clean = valid, "5", "1"
    rate = rng.uniform(0.18, 0.67)
    windows, failures = [], []
    for post in (False, True):
        for _ in range(SIZE):
            disrupted = post and group != "stable" and rng.random() < rate
            coupled = disrupted and group not in ("noise", "cleanup")
            bad_check = disrupted and group in (
                "recovered",
                "during_handler",
                "secondary",
                "cleanup",
                "twin_parent",
            )
            data = (
                invalid if coupled else valid,
                "" if bad_check else clean[1],
                "?" if disrupted or rng.random() < 0.11 else clean[2],
            )
            if not _execute(read, data, group, roles, telemetry.trace_operation):
                failures.append(data)
        windows.append(_rows(collector, rng, "post" if post else "pre", False))
    if bool(failures) != (group in FAULTS):
        raise AssertionError("control or intervention mismatch")
    # Score only by actual recovery of the same isolated function. The ranker
    # never receives the inputs, expected outcomes, policies or this oracle.
    owners = (roles[1], roles[0], roles[2])
    observed = set()
    for data in failures:
        recovered = [
            owners[i]
            for i in range(3)
            if _execute(
                read,
                (*data[:i], clean[i], *data[i + 1 :]),
                group,
                roles,
                lambda _: nullcontext(),
            )
        ]
        if len(recovered) != 1:
            raise AssertionError("expected one sufficient substitution")
        observed.update(recovered)
    if len(observed) > 1:
        raise AssertionError("inconsistent interventions")
    return windows, next(iter(observed), None)
