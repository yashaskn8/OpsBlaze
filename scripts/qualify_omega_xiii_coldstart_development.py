"""DEV-only cold-start assessment. Never accepts a held-apart SSO shard.

The input must match the previously named February archive byte-for-byte. The
fixed date cutoff and thresholds are applied chronologically; results describe
development only. Never score/reselect against previously opened August labels.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from array import array
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from backend.evaluation.causal_login_risk import LoginObservation, LoginRiskReplay
from backend.evaluation.login_context_prior import LoginContextPrior
from scripts.qualify_omega_xiii_rba import (
    COLUMNS,
    SOURCE_HASHES,
    SOURCE_SIZES,
    boolean,
    instant,
    metrics,
    optional,
    threshold,
)

CUT = datetime(2020, 2, 16, tzinfo=UTC).timestamp()


def collect(path: Path):
    if path.stat().st_size != SOURCE_SIZES[0]:
        raise ValueError("development file size mismatch")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SOURCE_HASHES[0]:
            raise ValueError("development data identity mismatch")
    import pyarrow.parquet as pq

    f = pq.ParquetFile(path)
    if f.metadata.num_rows != 1640000:
        raise ValueError("published development cardinality mismatch")
    local = LoginRiskReplay()
    population = LoginContextPrior()
    H = array("f")
    P = array("f")
    Y = bytearray()
    T = array("I")
    minute_rows = []
    s_prev = None
    m_prev = None

    def flush(m):
        if not minute_rows:
            return
        priors = population.observe_minute(m, (r for _, r, _ in minute_rows))
        h_values = []
        for t, g in itertools.groupby(minute_rows, key=lambda z: z[0]):
            h_values.extend(local.observe_batch(t, (r for _, r, _ in g)))
        for (t, _, label), prior, h in zip(minute_rows, priors, h_values, strict=True):
            H.append(h[1] if h is not None else -1.0)
            P.append(prior if prior is not None else -1.0)
            Y.append(label)
            T.append(int(t))
        minute_rows.clear()

    for batch in f.iter_batches(
        batch_size=2048, columns=list(COLUMNS), use_threads=False
    ):
        if set(batch.schema.names) != set(COLUMNS):
            raise ValueError("invalid development schema")
        columns = [
            batch.column(batch.schema.get_field_index(c)).to_pylist() for c in COLUMNS
        ]
        for user, stamp, co, asn, client, device, success, label in zip(
            *columns, strict=True
        ):
            t = instant(stamp)
            m = int(t // 60)
            if s_prev is not None and t < s_prev:
                raise ValueError("development events not ordered")
            if m != m_prev and minute_rows:
                flush(m_prev)
            if type(user) not in (str, int) or len(minute_rows) >= 20000:
                raise ValueError("unbounded development input")
            minute_rows.append(
                (
                    t,
                    LoginObservation(
                        str(user),
                        optional(co),
                        optional(asn),
                        optional(client),
                        optional(device),
                        boolean(success),
                    ),
                    boolean(label),
                )
            )
            m_prev = m
            s_prev = t
    flush(m_prev)
    if len(T) != f.metadata.num_rows:
        raise ValueError("incomplete development replay")
    return (
        np.frombuffer(H, dtype="float32"),
        np.frombuffer(P, dtype="float32"),
        np.frombuffer(Y, dtype="uint8").astype(bool),
        np.frombuffer(T, dtype="uint32"),
        population.evictions,
    )


def apply(values, cut):
    return (
        (values >= cut) & (values >= 0)
        if cut is not None
        else np.zeros(len(values), bool)
    )


def assess(H, P, Y, T, evictions):
    split = T < CUT
    day = T // 86400
    if not split.any() or split.all():
        raise ValueError("development split empty")
    warm = H >= 0
    out = {}
    if not warm.any() or warm.all():
        raise ValueError("development requires both observation histories")
    for budget in (1, 5, 10):
        # The single incumbent threshold is fit against every earlier non-case, as in the primary study.
        old = threshold(H[split], Y[split], budget)
        # Independent strata budgets keep the combined warm/cold earlier false-referral budget at or below target.
        wc = threshold(H[split & warm], Y[split & warm], budget)
        cc = threshold(P[split & (~warm)], Y[split & (~warm)], budget)
        old_pred = apply(H, old)
        new_pred = (warm & apply(H, wc)) | ((~warm) & apply(P, cc))
        out[str(budget)] = {}
        for partition, mask in (("earlier_fit", split), ("later_development", ~split)):
            out[str(budget)][partition] = {
                "original": metrics(
                    old_pred[mask].astype(float), Y[mask], day[mask], 0.5
                ),
                "hybrid": metrics(
                    new_pred[mask].astype(float), Y[mask], day[mask], 0.5
                ),
                "cold_only_hybrid": metrics(
                    (new_pred[mask & (~warm)]).astype(float),
                    Y[mask & (~warm)],
                    day[mask & (~warm)],
                    0.5,
                ),
            }
        out[str(budget)]["fixed_thresholds"] = {
            "incumbent": old,
            "warm": wc,
            "cold": cc,
        }
    populations = {}
    for name, mask in (("earlier_fit", split), ("later_development", ~split)):
        populations[name] = {
            "rows": int(mask.sum()),
            "positive_labels": int(Y[mask].sum()),
            "old_eligible": int((mask & warm).sum()),
            "old_eligible_positive": int((mask & warm & Y).sum()),
            "hybrid_eligible": int((mask & (warm | (P >= 0))).sum()),
            "hybrid_eligible_positive": int((mask & (warm | (P >= 0)) & Y).sum()),
            "cold_supported": int((mask & (~warm) & (P >= 0)).sum()),
        }
    return {
        "populations": populations,
        "budget_per_1000": out,
        "population_cell_evictions": evictions,
    }


def run(path):
    h, p, y, t, ev = collect(path)
    return {
        "source_and_rights": "Stephan Wiefling et al., Pump Up Password Security! (ACM TOPS 2022), https://doi.org/10.1145/3546069; synthesized data originally CC BY 4.0 https://github.com/das-group/rba-dataset. Aggregate results only.",
        "source_shard_sha256": SOURCE_HASHES[0],
        "earlier_vs_later_dev_cutoff_utc": "2020-02-16T00:00:00Z",
        "source_shard_only": "February 0000 from the prior study. No access to 0009 accepted; prior 0/9 held-apart result is unaffected.",
        "context_prior_commit": "71c717d0db27315c840194e6dc1c5806f5f813bc",
        "context_prior_sha256": "926f6bf60b64b6fac43b7c7b2ec0315a322d83da785042aa84afaf6b691b2133",
        "research_scope": "Secondary DEV-only experiment specified after the prior cold-start failure. The original development archive was previously used as a whole to choose thresholds; this is not a fresh external or hidden test.",
        "method": "Only already-observed login contexts and prior minute success/failure frequencies. Seven-day discounting and 32 pseudo-observations shrink subgroup failure rates toward population. Score is historical failure-context lift, not probability of takeover. No positive labels or exact IP in the model. Hybrid uses a per-stratum earlier-only cutoff with primary maximum one false referral per 1,000. No calibrator or threshold is trained on later development labels.",
        "context_prior_method_reference": "https://www.ndss-symposium.org/wp-content/uploads/2017/09/who-are-you-statistical-approach-measuring-user-authenticity.pdf (related general context/population principle; no claim to reproduce their model)",
        "triage_not_authority": True,
        "promotion_eligible": False,
        "effect_authorized": False,
        **assess(h, p, y, t, ev),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--february-development", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    result = run(args.february_development)
    args.output.write_text(
        json.dumps(result, sort_keys=True, allow_nan=False, indent=2) + "\n"
    )
