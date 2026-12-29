"""Offline evaluation custody. No labels or case names in the public reports."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import secrets
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from scripts.historical_evidence_io import read_source

BASE = Path("docs/engineering")
IV = BASE / "titan_genesis_iv"
V = BASE / "titan_genesis_v"
REV = "581eba39d0bfd2d397eded6cd7cbe3303255521a"
MANIFEST = "b73137ea8daf0e86b7728250d32a48c3334a70f07a0e0028917d31c62d988a0e"
CALIT = "19cc7b40a4c44defe674f409862785fd65534c78e9ac144582373ec35848a4f1"
FILES = ("env.json",) + tuple(
    f"{p}_{m}.parquet"
    for p in ("normal", "abnormal")
    for m in ("traces", "logs", "metrics")
)
CASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
PIN = "345862b71dda4c760470af1fec85cd2e8d328e14"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def write(path, payload):
    raw = (
        json.dumps(payload, sort_keys=True, indent=2, allow_nan=False).encode() + b"\n"
    )
    with path.open("xb") as handle:
        handle.write(raw)
    return sha(raw)


def roster(custody):
    raw = (custody / "manifest.jsonl").read_bytes()
    if sha(raw) != MANIFEST:
        raise ValueError("manifest pin")
    prior = json.loads((BASE / "titan_genesis_ii/W2_EXPOSURE_LEDGER.json").read_bytes())
    excluded = set(sum(prior["excluded_source_case_identity_hashes"].values(), []))
    if len(excluded) != 117:
        raise ValueError("prior size")
    for file, n in (("transfer_protocol.json", 21), ("peer_protocol.json", 24)):
        stage = sum(json.loads((IV / file).read_bytes())["cases"].values(), [])
        if len(stage) != n or len(set(stage)) != n or set(stage) & excluded:
            raise ValueError("IV exclusion")
        excluded.update(stage)
    # Published example case on pinned dataset card. No parsing of target fields.
    excluded.add("0aa3623116d620489fc811b91b2f93ebac44e84fd5c83d724937bb8828fbf780")
    groups = defaultdict(list)
    identities = set()
    for line in raw.splitlines():
        parsed = json.loads(line)
        name, system = parsed["name"], parsed["system"]
        token = sha(name.encode())
        if not CASE.fullmatch(name) or token in identities:
            raise ValueError("case identity invalid")
        identities.add(token)
        if token not in excluded and system in ("hs", "ts"):
            groups[system].append((token, name))
    if len(identities) != 455 or any(len(groups[s]) < 8 for s in ("hs", "ts")):
        raise ValueError("admission incomplete")
    return {s: sorted(groups[s])[:8] for s in ("hs", "ts")}


def calit(custody):
    raw = (custody / "calit.zip").read_bytes()
    if sha(raw) != CALIT:
        raise ValueError("calit source pin")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        data = archive.read("CalIt2.data")  # NEVER read events before prediction pin.
    rows = defaultdict(dict)
    for sensor, day, t, value in filter(
        None, csv.reader(io.StringIO(data.decode("ascii").rstrip("\r\n")))
    ):
        time = datetime.strptime(f"{day} {t}", "%m/%d/%y %H:%M:%S")
        if sensor not in ("7", "9") or sensor in rows[time] or not value.isdigit():
            raise ValueError("malformed or duplicate count")
        rows[time][sensor] = int(value)
    t = sorted(rows)
    if len(t) != 5040 or any(set(v) != {"7", "9"} for v in rows.values()):
        raise ValueError("incomplete sensors")
    if any(b - a != timedelta(minutes=30) for a, b in zip(t, t[1:])):
        raise ValueError("discontinuous local source clock")
    return t, rows, sha(data)


def freeze(custody):
    if os.stat(custody).st_mode & 0o077:
        raise ValueError("private directory must not be world/group readable")
    rostered = roster(custody)
    t, _, datapin = calit(custody)
    seed = secrets.randbits(63)
    with (custody / "causal_seed").open("x") as f:
        f.write(str(seed))
    return write(
        V / "w6_custody_freeze.json",
        dict(
            source_commit=PIN,
            source_tree="17f912af4a29a11d38bfdd6289f0c464c2503074",
            historical_protocols={
                src.name: sha(src.read_bytes())
                for src in sorted(IV.glob("*"))
                if src.is_file()
            },
            ops=dict(
                manifest_sha256=MANIFEST,
                rev=REV,
                selection="smallest 8 unexposed SHA-256 name digests per HS/TS; exclude II 117, IV 21+24, and pinned README example. III used prior II aggregate, no further roster in III record. No replacement or incomplete grades.",
                cases={s: [k for k, _ in l] for s, l in rostered.items()},
                scope="public same-testbed capture; retrospective phase-aligned 120s reference + last 60s normal vs first 60s after injection; no fresh enterprise or fault-domain certification",
            ),
            calit=dict(
                doi="10.24432/C5NG78",
                creator="Jon Hutchins",
                license="CC BY 4.0",
                archive_sha256=CALIT,
                features_sha256=datapin,
                shape=[len(t), 2],
                split_intervals=[1680, 1008, 2352],
                labels_opened=False,
                clock="local half-hour close as published; point target [start,end), any intervals crossing split enumerated; no counts for future interval; labels mark scheduled events only",
            ),
            causal=dict(
                seed_commitment=sha(str(seed).encode()),
                families=6,
                replicates_per_family=32,
                arms_per_graph=6,
                freeze="Paired IV old, IV historical corrected, IV support-binding correction, III sparse, native, simple controls; clustered graph resampling within each family. No tuning, no gate credit for abstention. Independent private simulated innovations; not fresh production.",
            ),
            separation="Custodian and model developers share one OS principal; procedural separation only. Never label this external independence.",
        ),
    )


def fetch_case(custody, item):
    token, name = item
    path = custody / token
    path.mkdir(exist_ok=True)
    prefix = "cases/" + name + "/"
    tree_url = (
        "https://huggingface.co/api/datasets/anon-ops/ops-lite/tree/"
        + REV
        + "/"
        + prefix[:-1]
    )
    opts = dict(agent="OpsBlazeResearch/1.0", timeout=40)
    tree = json.loads(read_source(tree_url, limit=1_000_000, **opts))
    received = {}
    for file in FILES:
        entries = [e for e in tree if e.get("path") == prefix + file]
        if len(entries) != 1:
            if file == "env.json" or entries:
                raise ValueError("missing envelope or ambiguous input")
            received[file] = None
            continue
        e = entries[0]
        size = e["size"]
        if e["type"] != "file" or type(size) is not int or not 0 < size <= 20_000_000:
            raise ValueError("unapproved size/type")
        tgt = path / file
        b = (
            tgt.read_bytes()
            if tgt.is_file()
            else read_source(
                "https://huggingface.co/datasets/anon-ops/ops-lite/resolve/"
                + REV
                + "/"
                + prefix
                + file,
                limit=size,
                **opts,
            )
        )
        if "lfs" in e:
            expected = e["lfs"]["oid"]
            actual = sha(b)
        else:
            expected = e["oid"]
            actual = hashlib.sha1(
                b"blob " + str(len(b)).encode() + b"\0" + b, usedforsecurity=False
            ).hexdigest()
        if expected != actual or len(b) != size:
            raise ValueError("publisher blob mismatch")
        if not tgt.is_file():
            with tgt.open("xb") as fd:
                fd.write(b)
        received[file] = dict(size=size, sha256=sha(b))
    return token, received


def fetch(custody):
    if (V / "w6_enterprise_admission_stop.json").is_file():
        raise ValueError("withdrawn cohort: no further collection")
    rows = roster(custody)
    frozen = json.loads((V / "w6_custody_freeze.json").read_bytes())["ops"]["cases"]
    if frozen != {s: [k for k, _ in l] for s, l in rows.items()}:
        raise ValueError("source roster changed")
    with ThreadPoolExecutor(max_workers=3) as pool:
        inputs = dict(
            pool.map(lambda it: fetch_case(custody, it), sum(rows.values(), []))
        )
    return write(V / "w6_enterprise_input.json", inputs)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("mode", choices=("freeze", "fetch"))
    arg.add_argument("custody", type=Path)
    args = arg.parse_args()
    print((freeze if args.mode == "freeze" else fetch)(args.custody))
