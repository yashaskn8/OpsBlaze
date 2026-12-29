"""Opt-in, request-local admission of independently signed forecast receipts.

A signature proves the pinned custodian asserted these bytes, not measurement
truth or timely external publication. No public endpoint, key discovery, data
store, effect capability or stream state survives this call.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from backend.evaluation.genesis2_delayed_feedback import DelayedOnlineRaw

MAX_SLOTS = 500
MAX_PERIOD = (MAX_SLOTS - 8) // 7
MAX_EPOCH = 253_402_300_799  # latest representable whole UTC second, year 9999
MAX_CADENCE = 31_622_400
IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,128}", re.ASCII)
DIGEST = re.compile(r"[a-f0-9]{64}", re.ASCII)


class ReceiptAdmissionError(ValueError):
    """The entire request is rejected before any forecast learning."""


@dataclass(frozen=True, slots=True)
class VerifiedForecastReceipt:
    tenant: str
    stream: str
    step_seconds: int
    observed_epoch: int
    received_epoch: int
    outcome_sha256: str
    value: int | float
    signature: bytes


def _identity(value):
    return type(value) is str and IDENT.fullmatch(value) is not None


def _integer(value, lower, upper):
    return type(value) is int and lower <= value <= upper


def _reading(value):
    return type(value) in (int, float) and -1e100 <= value <= 1e100


def receipt_statement(receipt: VerifiedForecastReceipt) -> bytes:
    """Strict canonical schema; Ed25519 signs these exact UTF-8 bytes."""
    if type(receipt) is not VerifiedForecastReceipt:
        raise ReceiptAdmissionError("unsupported receipt type")
    if not _identity(receipt.tenant) or not _identity(receipt.stream):
        raise ReceiptAdmissionError("invalid receipt scope")
    if not (_integer(receipt.step_seconds, 1, MAX_CADENCE)
            and _integer(receipt.observed_epoch, 0, MAX_EPOCH)
            and _integer(receipt.received_epoch, receipt.observed_epoch, MAX_EPOCH)):
        raise ReceiptAdmissionError("invalid receipt chronology")
    if (type(receipt.outcome_sha256) is not str or DIGEST.fullmatch(receipt.outcome_sha256) is None
            or not _reading(receipt.value)):
        raise ReceiptAdmissionError("invalid outcome identity or reading")
    # Domain separation and explicit field list. This is an OpsBlaze schema,
    # not a claim to implement general JSON Canonicalization Scheme.
    return json.dumps({
        "purpose": "opsblaze-forecast-observation-v1",
        "tenant": receipt.tenant,
        "stream": receipt.stream,
        "step_seconds": receipt.step_seconds,
        "observed_epoch": receipt.observed_epoch,
        "received_epoch": receipt.received_epoch,
        "outcome_sha256": receipt.outcome_sha256,
        "value": receipt.value,
    }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def forecast_verified_receipts(
    receipts: list[VerifiedForecastReceipt] | tuple[VerifiedForecastReceipt, ...],
    *,
    verifier_pin: Ed25519PublicKey,
    tenant: str,
    stream: str,
    start_epoch: int,
    slots: int,
    step_seconds: int,
    period: int = 24,
    max_delay: int = 6,
    lower_bound: float | None = 0.0,
) -> dict:
    """Replay only verified, bounded historical measurements at their receipt ticks.

    A trusted caller supplies the independently pinned verifier *outside* the
    receipts, and the expected stream, start and cutoff. observed_epoch is a
    closed measurement slot. received_epoch is that slot's first verified
    delivery tick, rounded *up* to cadence if necessary by the issuer. Every
    receipt must have been available by the request cutoff. The outcome digest
    is the trusted issuer's stable externally adjudicated identity, not a hash
    invented by this learner. Different physical observations with equal value
    are valid. No cross-request history, learner checkpoint, promotion or
    authority is established. A faulty/malicious pinned issuer can still lie.
    """
    if (not isinstance(verifier_pin, Ed25519PublicKey) or not _identity(tenant) or not _identity(stream)
            or not _integer(start_epoch, 0, MAX_EPOCH) or not _integer(slots, 1, MAX_SLOTS)
            or not _integer(step_seconds, 1, MAX_CADENCE)
            or not _integer(period, 2, MAX_PERIOD) or not _integer(max_delay, 0, 24)
            or (lower_bound is not None and not _reading(lower_bound))):
        raise ReceiptAdmissionError("invalid verifier, stream or bounded forecast configuration")
    end_epoch = start_epoch + (slots - 1) * step_seconds
    if end_epoch + max(6, max_delay) * step_seconds > MAX_EPOCH:
        raise ReceiptAdmissionError("forecast clock outside supported range")
    if type(receipts) not in (list, tuple) or len(receipts) > slots:
        raise ReceiptAdmissionError("bounded receipt roster required")
    roster = tuple(receipts)
    if len(roster) > slots:
        raise ReceiptAdmissionError("bounded receipt roster required")

    admitted = []
    seen_slots, seen_outcomes = set(), set()
    for item in roster:
        if type(item) is not VerifiedForecastReceipt:
            raise ReceiptAdmissionError("invalid signed record")
        # Pin the exact scalar snapshot consumed after verification.
        row = VerifiedForecastReceipt(
            item.tenant, item.stream, item.step_seconds, item.observed_epoch, item.received_epoch,
            item.outcome_sha256, item.value, item.signature,
        )
        payload = receipt_statement(row)
        if (type(row.signature) is not bytes or len(row.signature) != 64
                or (row.tenant, row.stream, row.step_seconds) != (tenant, stream, step_seconds)):
            raise ReceiptAdmissionError("receipt signature or scope mismatch")
        obs, rem_o = divmod(row.observed_epoch - start_epoch, step_seconds)
        received, rem_r = divmod(row.received_epoch - start_epoch, step_seconds)
        if rem_o or rem_r or not (0 <= obs <= received < slots) or received - obs > max_delay:
            raise ReceiptAdmissionError("receipt outside declared calendar/availability window")
        if obs in seen_slots or row.outcome_sha256 in seen_outcomes:
            raise ReceiptAdmissionError("duplicate slot or outcome identity")
        try:
            verifier_pin.verify(row.signature, payload)
        except InvalidSignature as exc:
            raise ReceiptAdmissionError("unverified receipt signature") from exc
        seen_slots.add(obs)
        seen_outcomes.add(row.outcome_sha256)
        admitted.append((received, obs, row.value, hashlib.sha256(payload + row.signature).digest()))

    # The first learner construction occurs only after complete roster validation.
    # Reorder valid deliveries chronologically; no later receipt can become a
    # training target before its signed receipt time.
    admitted.sort(key=lambda row: (row[0], row[1]))
    roster_digest = hashlib.sha256()
    batches = [[] for _ in range(slots)]
    for received, observed, value, record_digest in admitted:
        roster_digest.update(record_digest)
        batches[received].append((observed, value))
    learner = DelayedOnlineRaw(period=period, lower=lower_bound, max_delay=max_delay)
    result = {}
    for batch in batches:
        result = learner.step(batch)
    forecast = {h: result[h]["online_raw"] for h in result}
    for point, lo, hi in forecast.values():
        if (not math.isfinite(point) or ((lo is None) != (hi is None))
                or (lo is not None and not (math.isfinite(lo) and math.isfinite(hi) and lo <= point <= hi))
                or (lower_bound is not None and (point < lower_bound or (lo is not None and lo < lower_bound)))):
            raise ArithmeticError("nonfinite or unordered local forecast")
    state = "insufficient" if not forecast else (
        "point_only" if any(lo is None or hi is None for _, lo, hi in forecast.values()) else "empirical"
    )
    return {
        "state": state,
        "horizons": forecast,
        "admitted_receipts": len(admitted),
        "unobserved_slots_at_cutoff": slots - len(admitted),
        "receipt_roster_sha256": roster_digest.hexdigest(),
        "verifier_pin_sha256": hashlib.sha256(verifier_pin.public_bytes_raw()).hexdigest(),
        "first_epoch": start_epoch,
        "last_evaluation_tick": end_epoch,
        "last_admitted_receipt_epoch": start_epoch + admitted[-1][0] * step_seconds if admitted else None,
        "effect_authorized": False,
        "promotion_eligible": False,
    }
