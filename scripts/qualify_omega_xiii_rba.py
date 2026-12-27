"""Preregistered offline risk ranking with honest no-history abstention and a validation-only review budget."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from array import array
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from backend.evaluation.causal_login_risk import LoginObservation, LoginRiskReplay

SOURCE_HASHES = (
    "39a882c7e6d732985a92197b737c266e70051e504921a24cf86a557116f4a703",
    "9ac7bd022242220bef6b107067d31c2704a3c9eab18c3138b9c5b641cb0de8e6",
)
SOURCE_SIZES = (90853224, 87748776)
COLUMNS = (
    "User ID",
    "Login Timestamp",
    "Country",
    "ASN",
    "Browser Name and Version",
    "Device Type",
    "Login Successful",
    "Is Account Takeover",
)


def boolean(value):
    if type(value) is bool:
        return value
    if type(value) is str and value.lower() in ("true", "false"):
        return value.lower() == "true"
    raise ValueError("unknown boolean in source")


def instant(value):
    if isinstance(value, str) and len(value) <= 64:
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise TypeError("invalid archive timestamp")
    # An anonymized time axis, not time-of-day/geolocation evidence.
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value).timestamp()


def optional(value):
    if value is None:
        return None
    if type(value) not in (int, str):
        raise ValueError("invalid context")
    text = str(value).strip()
    if text in {"", "?", "-", "(empty)", "Unknown"}:
        return None
    if len(text) > 128:
        raise ValueError("oversized context")
    return text


def read_scores(path, idx):
    import pyarrow.parquet as pq

    if path.stat().st_size != SOURCE_SIZES[idx]:
        raise ValueError("unexpected source size")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SOURCE_HASHES[idx]:
            raise ValueError("unverified shard")
    source = pq.ParquetFile(path)
    if not 1 <= source.metadata.num_rows <= 2500000:
        raise ValueError("oversized source")
    model = LoginRiskReplay()
    us = set()
    lo = math.inf
    hi = -math.inf
    alpha = array("f")
    beta = array("f")
    ys = bytearray()
    days = array("I")
    ready = []

    def flush(t):
        if not ready:
            return
        scores = model.observe_batch(t, (e for e, y in ready))
        for pair, (_, truth) in zip(scores, ready, strict=True):
            a, b = pair if pair is not None else (-1.0, -1.0)
            alpha.append(a)
            beta.append(b)
            ys.append(truth)
            days.append(int(t // 86400))
        ready.clear()

    for batch in source.iter_batches(
        batch_size=2048, columns=list(COLUMNS), use_threads=False
    ):
        if set(batch.schema.names) != set(COLUMNS) or len(batch.schema.names) != len(
            COLUMNS
        ):
            raise ValueError("unexpected upstream schema")
        for user, stamp, country, asn, browser, device, success, label in zip(
            *(
                batch.column(batch.schema.get_field_index(name)).to_pylist()
                for name in COLUMNS
            ),
            strict=True,
        ):
            t = instant(stamp)
            if t < hi:
                raise ValueError("source is not ordered")
            if t != hi and ready:
                flush(hi)
            lo = min(lo, t)
            hi = t
            if type(user) not in (str, int):
                raise ValueError("invalid pseudonym")
            user = str(user)
            us.add(user)
            if len(ready) >= 20000:
                raise ValueError("instant exceeds row budget")
            ready.append(
                (
                    LoginObservation(
                        user,
                        optional(country),
                        optional(asn),
                        optional(browser),
                        optional(device),
                        boolean(success),
                    ),
                    boolean(label),
                )
            )
    flush(hi)
    if len(alpha) != source.metadata.num_rows:
        raise ValueError("incomplete replay")
    y = np.frombuffer(ys, dtype="uint8").astype(bool)
    a = np.frombuffer(alpha, dtype="float32")
    b = np.frombuffer(beta, dtype="float32")
    d = np.frombuffer(days, dtype="uint32")
    return (
        a,
        b,
        y,
        d,
        us,
        {
            "rows": len(y),
            "first_epoch": lo,
            "last_epoch": hi,
            "positive_annotations": int(y.sum()),
            "eligible_with_history": int((a >= 0).sum()),
            "positive_annotations_with_history": int(y[a >= 0].sum()),
            "distinct_pseudonyms": len(us),
            "distinct_days": int(np.unique(d).size),
            "history_evictions": model.evictions,
        },
    )


def threshold(scores, truth, budget):
    # Entire validation negative population includes abstentions. Choose the
    # least strict observed rank whose WHOLE tied group fits the false-review limit.
    all_negative = int((~truth).sum())
    counts = Counter(map(float, scores[(~truth) & (scores >= 0)]))
    total = 0
    result = None
    for value, n in sorted(counts.items(), reverse=True):
        if (total + n) * 1000 > budget * all_negative:
            break
        total += n
        result = value
    return result


def metrics(scores, y, days, threshold):
    pred = (
        np.zeros(len(y), dtype=bool)
        if threshold is None
        else (scores >= threshold) & (scores >= 0)
    )
    tp = int((pred & y).sum())
    fp = int((pred & (~y)).sum())
    fn = int(y.sum()) - tp
    tn = len(y) - int(y.sum()) - fp
    unique, inv = np.unique(days, return_inverse=True)
    daily_fp = np.bincount(inv, weights=pred & (~y))
    daily_neg = np.bincount(inv, weights=~y)
    rates = []
    if len(unique) >= 2:
        rng = np.random.default_rng(42)
        for _ in range(1000):
            ix = rng.integers(len(unique), size=len(unique))
            denom = daily_neg[ix].sum()
            if denom:
                rates.append(float(1000 * daily_fp[ix].sum() / denom))
    ci = lambda k, n: None if not n else _wilson(k, n)
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "reviewed": tp + fp,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall_including_abstentions": tp / (tp + fn) if tp + fn else None,
        "recall_wilson_iid_sensitivity": ci(tp, tp + fn),
        "false_referrals_per_1000_other_attempts": 1000 * fp / (fp + tn)
        if fp + tn
        else None,
        "false_referrals_per_1000_day_bootstrap_95_sensitivity": list(
            map(float, np.quantile(rates, [0.025, 0.975]))
        )
        if rates
        else None,
    }


def _wilson(k, n):
    z = 1.959963984540054
    p = k / n
    d = 1 + z * z / n
    h = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / d
    c = (p + z * z / (2 * n)) / d
    return [max(0.0, c - h), min(1.0, c + h)]


def run(a, b):
    v = read_scores(a, 0)
    e = read_scores(b, 1)
    if v[5]["last_epoch"] >= e[5]["first_epoch"]:
        raise ValueError("no chronological separation between shards")
    methods = {}
    for i, name in enumerate(("country_only", "corroborated_context")):
        methods[name] = {}
        for budget in (1, 5, 10):
            cut = threshold(v[i], v[2], budget)
            methods[name][str(budget)] = {
                "validation_budget_per_1000": budget,
                "threshold": cut,
                "validation": metrics(v[i], v[2], v[3], cut),
                "held_apart": metrics(e[i], e[2], e[3], cut),
            }
    return {
        "source_author": "Stephan Wiefling, Paul René Jørgensen, Sigurd Thunem and Luigi Lo Iacono, Pump Up Password Security! Evaluating and Enhancing Risk-Based Authentication on a Real-World Large-Scale Online Service (ACM TOPS, 2022).",
        "license": "CC BY 4.0 original release; attribution; aggregate research results only, no raw data redistributed.",
        "source": "https://github.com/das-group/rba-dataset",
        "source_deposit": "https://doi.org/10.5281/zenodo.6782156",
        "study": "https://doi.org/10.1145/3546069",
        "source_mirror": "https://huggingface.co/datasets/ersindemirel94/rba-dataset",
        "raw_mirror_revision": "933d3a43ceba49f4e16bdb1ec5a8482667312391",
        "converted_revision": "1a695b2438c77898b31010b3d42808d9a5bd5098",
        "mirror_sha256_of_complete_files": list(SOURCE_HASHES),
        "population": "First (0000) and last (0009) of 10 files in the mirror's partial conversion. Each shard starts with cold history. Not all 33M attempts. Source depositor zip digest not independently compared because direct access failed. The mirror metadata does not replace original CC BY attribution.",
        "target": "Research provider's Is Account Takeover annotation carried into its privacy-synthesized data, not direct access to incident dossiers. Is Attack IP, RTT, raw IP, label, user agent text and later outcomes are not classifier inputs. Login Successful is known before retrospective triage; this is not a pre-login forecast or prevention system.",
        "frozen_comparator_commit": "cc56291770b322e0bcc2e50516b037421d9443ee",
        "frozen_comparator_sha256": "77f50efd55ae18ddc781087c43f32e12377fda7e19935ade5f280dec80ee8682",
        "selection": "Primary budget 1 false referral per 1,000 other validation attempts. Supplemental sensitivity at 5 and 10. Entire tied score groups move together. Thresholds fixed before applying held-apart labels. No threshold can imply compromise. Abstentions and failures remain in full positive denominator.",
        "validation": v[5],
        "held_apart": e[5],
        "overlap_in_user_pseudonyms": len(v[4] & e[4]),
        "measurements": methods,
        "limitations": [
            "User overlap is reported; this is a held-apart time slice of one synthesized provider estate, not a different provider or prospective deployment.",
            "Most first-seen or sparse-history users cannot be scored. Population alerts and uncertainty may be highly unstable for rare positives.",
            "Daily-block bootstrap captures only within-slice variability. Wilson sensitivity treats records as independent and can be optimistic. No actual production review cost, global false-positive rate, or field success measured.",
            "Generic novelty comparator is not a tuned implementation of Freeman et al. and not OpsBlaze's deployed incident engine.",
        ],
        "effect_authorized": False,
        "promotion_eligible": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--validation", required=True, type=Path)
    p.add_argument("--held-apart", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    q = p.parse_args()
    q.output.write_text(
        json.dumps(
            run(q.validation, q.held_apart), sort_keys=True, allow_nan=False, indent=2
        )
        + "\n"
    )
