"""Custodian-only EnAS admission. Never give the learner source bytes or the key.

This exact-source adapter projects physical changes independently of ME/HE/UE/PV.
It emits separately hashed masked panels and a PRIVATE cycle key. A projection is
not permission to score: the custodian must verify marker semantics and approve.
"""
from __future__ import annotations

from collections import Counter
import csv
from dataclasses import dataclass
from datetime import datetime
from hashlib import file_digest
import json
from pathlib import Path
import argparse

import numpy as np

NROWS = 219_893
NAMES = tuple(s for j in range(1, 7) for s in (f"C{j}", f"LS{j}")) + tuple(
    f"{s}{j}" for j in (1, 2) for s in ("TS", "BS", "ES", "RS", "EA", "BA", "VA", "S")
)
LABELS = ("ME", "HE", "UE")
WIDTH = 28
SOURCE_MD5 = "eb4bb9920e84993047e37514a48897ad"


@dataclass
class Day:
    bits: list
    times: list
    segments: list
    raw_index: list
    cycles: list
    marker_rows: int = 0
    unmapped_markers: int = 0
    labels_cross_cycle: int = 0
    duplicate_rows: int = 0
    marker_duplicate_rows: int = 0
    gap_count: int = 0


def project_day(clock, physical, markers):
    """Clock is integer within-day seconds. No marker branch controls the projection.

    Initial arbitrary snapshot is not a verified physical change. Its clock is not
    retained and cannot create artificial dwell evidence if it was operator-only.
    All indices in the private label mapper are raw source-order indices.
    """
    if (clock.ndim != 1 or physical.shape != (len(clock), WIDTH)
            or markers.shape != (len(clock), 3) or not len(clock)
            or np.any(np.diff(clock) < 0)
            or not np.isin(physical, [0, 1]).all()
            or not np.isin(markers, [0, 1]).all()):
        raise ValueError("invalid day clock, physical states or markers")
    changes = np.flatnonzero(np.any(physical[1:] != physical[:-1], axis=1)) + 1
    mark = markers.any(axis=1)
    duplicates = len(clock) - 1 - len(changes)
    not_change = np.ones(len(clock), bool)
    not_change[changes] = False
    d = Day([], [], [], [], [], int(mark.sum()), duplicate_rows=duplicates,
            marker_duplicate_rows=int((mark & not_change).sum()))
    if not len(changes):
        d.unmapped_markers = int(mark.sum())
        return d

    previous = None
    segment_begin = None
    segment_start_idx = None
    rises = []
    source_cycle = np.full(len(clock), -1, dtype=int)

    def complete_cycle(start, end):
        # Independent physical boundaries. The key alone consumes markers.
        a, b = d.raw_index[start], d.raw_index[end]
        truth = bool(mark[a:b].any())
        source_cycle[a:b] = len(d.cycles)
        d.cycles.append((start, end, truth))

    for i in changes:
        i = int(i)
        t = int(clock[i])
        if previous is None or t - previous > 300:
            if previous is not None:
                d.gap_count += 1
            if segment_start_idx is not None:
                d.segments.append((segment_start_idx, len(d.bits)))
            segment_start_idx = len(d.bits)
            segment_begin = t
            rises = []
        j = len(d.bits)
        d.bits.append(physical[i].tolist())
        d.times.append(t - segment_begin)
        d.raw_index.append(i)
        # The post-gap first state is an unknown starting condition; do not
        # infer a rise from a pre-gap snapshot.
        if j != segment_start_idx and physical[i - 1, NAMES.index("LS3")] == 0 and physical[i, NAMES.index("LS3")] == 1:
            if rises:
                complete_cycle(rises[-1], j)
            rises.append(j)
        previous = t
    d.segments.append((segment_start_idx, len(d.bits)))
    d.unmapped_markers = int((mark & (source_cycle < 0)).sum())
    # A sustained annotation that crosses boundaries needs explicit source
    # adjudication; never reinterpret it as multiple known individual faults.
    for col in range(3):
        run_start = np.flatnonzero(markers[:, col].astype(bool) & ~np.r_[False, markers[:-1, col].astype(bool)])
        run_end = np.flatnonzero(markers[:, col].astype(bool) & ~np.r_[markers[1:, col].astype(bool), False]) + 1
        for a, b in zip(run_start, run_end, strict=True):
            if len(set(source_cycle[a:b].tolist())) > 1:
                d.labels_cross_cycle += 1
    return d


def _digest(p, algorithm="sha256"):
    with p.open("rb") as f:
        return file_digest(f, algorithm).hexdigest()


def _read(path):
    if path.stat().st_size > 24_000_000 or _digest(path, "md5") != SOURCE_MD5:
        raise ValueError("untrusted publisher bytes or source budget exceeded")
    result = []
    expected = {x.upper() for x in (*NAMES, *LABELS, "Timestamp", "PV")}
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        header = f.readline()
        # Delimiter choice considers only documented metadata/header, never values.
        delimiters = []
        for sep in (",", ";", "\t"):
            fields = [x.strip().upper() for x in next(csv.reader([header], delimiter=sep, strict=True))]
            if len(fields) == len(expected) and set(fields) == expected:
                delimiters.append((sep, fields))
        if len(delimiters) != 1:
            raise ValueError("source header is not the documented unique field roster")
        sep, columns = delimiters[0]
        ix = {name: columns.index(name) for name in expected}
        reader = csv.reader(f, delimiter=sep, strict=True)
        prior = None
        current = None
        clocks, bits, labels = [], [], []
        count = ties = 0

        def close():
            result.append((current.isoformat(), project_day(np.array(clocks, dtype=np.int64),
                           np.array(bits, dtype=np.uint8), np.array(labels, dtype=np.uint8))))

        for row in reader:
            if len(row) != len(expected):
                raise ValueError("incomplete or extra source fields")
            count += 1
            if count > NROWS:
                raise ValueError("source exceeds expected roster")
            raw = row[ix["TIMESTAMP"]].strip()
            t = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
            if t.strftime("%Y-%m-%d %H:%M:%S") != raw or prior is not None and t < prior:
                raise ValueError("unverified source timestamp format/order")
            ties += prior is not None and t == prior
            if current != t.date():
                if current is not None:
                    close()
                current = t.date()
                clocks, bits, labels = [], [], []
            fields = [row[ix[k]].strip() for k in (*NAMES, *LABELS)]
            if any(v not in ("0", "1") for v in fields):
                raise ValueError("unexpected non-binary physical or marker value")
            values = [int(x) for x in fields]
            clocks.append(t.hour * 3600 + t.minute * 60 + t.second)
            bits.append(values[:WIDTH])
            labels.append(values[WIDTH:])
            prior = t
        if clocks:
            close()
    if count != NROWS:
        raise ValueError("incomplete archive roster")
    return result, ties


def _suffix(days, limit):
    selected = []
    n = 0
    for day in reversed(days):
        m = len(day[1].bits)
        if n + m > limit:
            break
        n += m
        selected.append(day)
    if not selected:
        raise ValueError("single final day exceeds reference budget")
    return list(reversed(selected))


def _assemble(days):
    times, bits, segments, day_offsets, cycle_rows = [], [], [], [0], []
    for index, (_, d) in enumerate(days):
        offset = len(times)
        times.extend(d.times)
        bits.extend(d.bits)
        segments.extend((offset+a, offset+b) for a, b in d.segments)
        cycle_rows.extend((index, offset+a, offset+b, int(y)) for a, b, y in d.cycles)
        day_offsets.append(len(times))
    masked = dict(times=np.asarray(times, dtype=np.int64), bits=np.asarray(bits, dtype=np.uint8).reshape(-1, WIDTH),
                  segments=np.asarray(segments, dtype=np.int64).reshape(-1, 2),
                  day_offsets=np.asarray(day_offsets, dtype=np.int64))
    private = np.asarray(cycle_rows, dtype=np.int64).reshape(-1, 4)
    return masked, private


def _profile(days):
    count = Counter()
    for _, d in days:
        count.update(canonical_rows=len(d.bits), completed_cycles=len(d.cycles),
                     marker_rows=d.marker_rows, unmapped_marker_rows=d.unmapped_markers,
                     sustained_marker_runs_cross_boundary=d.labels_cross_cycle,
                     omitted_unchanged_rows=d.duplicate_rows,
                     marked_nontransition_rows=d.marker_duplicate_rows,
                     physical_gap_resets=d.gap_count,
                     leading_or_trailing_partial_rows=len(d.bits)-sum(b-a for a,b,_ in d.cycles))
        pos = sum(y for _,_,y in d.cycles)
        neg = len(d.cycles)-pos
        count.update(positive_cycles=pos, negative_cycles=neg, positive_days=int(pos>0),
                     negative_days=int(neg>0), days=1,
                     eligible_physical_changes=sum(max(0,b-a-1) for a,b in d.segments))
    return dict(count)


def admit(source, private_directory):
    """Admission only. All files remain under custodian control until W6 review."""
    days, ties = _read(source)
    n = len(days)
    i, j = n//2, 7*n//10
    if min(i,n-j) < 3 or j-i < 2:
        raise ValueError("insufficient chronological days")
    partitions = {"fit": _suffix(days[:i],50000), "cal": _suffix(days[i:j],25000), "held":days[j:]}
    receipt = dict(source_sha256=_digest(source), source_md5=SOURCE_MD5, source_rows=NROWS,
                   ties_need_source_order_adjudication=ties, original_profile=_profile(days),
                   partitions={k:_profile(v) for k,v in partitions.items()}, source_days=n,
                   candidate_admitted=False, score_authorized=False,
                   marker_semantics_verified=False, row_order_verified=False,
                   physical_boundary_verified=False, promotion_eligible=False)
    held, cal = (receipt["partitions"][k] for k in ("held","cal"))
    receipt["numerical_support_gate"] = (
        len(partitions["fit"]) >= 3 and len(partitions["cal"]) >= 2
        and held.get("positive_cycles", 0)>=10 and held.get("negative_cycles", 0)>=10
        and held.get("positive_days", 0)>=3 and held.get("negative_days", 0)>=3
        and cal.get("eligible_physical_changes", 0)>=128
        and receipt["partitions"]["fit"].get("eligible_physical_changes",0)>=64)
    private_directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    for partition, selected in partitions.items():
        masked, private = _assemble(selected)
        mf = private_directory / f"{partition}_features.npz"
        kf = private_directory / f"{partition}_PRIVATE_key.npy"
        with mf.open("xb") as f:
            np.savez_compressed(f, **masked)
        with kf.open("xb") as f:
            np.save(f, private, allow_pickle=False)
        mf.chmod(0o600)
        kf.chmod(0o600)
        receipt["partitions"][partition].update(features_sha256=_digest(mf), private_key_sha256=_digest(kf))
    with (private_directory / "admission.json").open("x") as f:
        json.dump(receipt, f, sort_keys=True, indent=2, allow_nan=False)
    (private_directory / "admission.json").chmod(0o600)
    return receipt


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("private_directory", type=Path)
    a = p.parse_args()
    # Do not print private values, dates or label-derived rows into learner output.
    admit(a.source, a.private_directory)
