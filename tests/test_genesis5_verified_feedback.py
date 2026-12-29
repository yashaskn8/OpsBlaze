"""Controls for signed local receipt admission; no real-world effects or credentials."""

from dataclasses import replace
import hashlib
import math
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.evaluation.genesis2_delayed_feedback import DelayedOnlineRaw
from backend.evaluation import genesis5_verified_feedback as vf

FIRST = 1_700_000_000
CADENCE = 3600


def signed(key, event_slot, receipt_slot, value, *, digest=None, tenant="a", stream="metric"):
    row = vf.VerifiedForecastReceipt(
        tenant, stream, CADENCE, FIRST + event_slot * CADENCE, FIRST + receipt_slot * CADENCE,
        digest or hashlib.sha256(f"physical-measurement-{event_slot}".encode()).hexdigest(), value, b"",
    )
    return replace(row, signature=key.sign(vf.receipt_statement(row)))


class TestVerifiedReceiptReplay(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.cfg = dict(verifier_pin=self.key.public_key(), tenant="a", stream="metric",
                        start_epoch=FIRST, slots=120, step_seconds=CADENCE)

    def test_matched_model_receipt_time_not_event_time_and_order(self):
        observations = [signed(self.key, i, i + i % 3, 10 + math.sin(i))
                        for i in range(117) if i % 10]
        old = DelayedOnlineRaw()
        for slot in range(120):
            out = old.step([(i, 10 + math.sin(i)) for i in range(117) if i % 10 and i + i % 3 == slot])
        actual = {h: row["online_raw"] for h, row in out.items()}
        result = vf.forecast_verified_receipts(observations[::-1], **self.cfg)
        self.assertEqual(result["horizons"], actual)
        self.assertEqual(result, vf.forecast_verified_receipts(observations, **self.cfg))
        self.assertEqual(result["admitted_receipts"], len(observations))
        self.assertEqual(result["unobserved_slots_at_cutoff"], 120 - len(observations))
        self.assertFalse(result["effect_authorized"])
        self.assertFalse(result["promotion_eligible"])

    def test_same_physical_outcome_cannot_reenter_under_new_slot(self):
        a = signed(self.key, 1, 2, 15.)
        b = signed(self.key, 3, 4, 15., digest=a.outcome_sha256)
        # Legacy tuple-only interface cannot represent the duplicate identity.
        old = DelayedOnlineRaw()
        for batch in ([], [], [(1, 15.)], [], [(3, 15.)]):
            old.step(batch)
        self.assertEqual(old.grid, {1: 15., 3: 15.})
        with patch.object(vf, "DelayedOnlineRaw") as constructor:
            with self.assertRaisesRegex(vf.ReceiptAdmissionError, "duplicate"):
                vf.forecast_verified_receipts([a, b], **self.cfg)
            constructor.assert_not_called()
        # Same numeric value from a genuinely distinct signed observation is valid.
        c = signed(self.key, 3, 4, 15.)
        self.assertEqual(vf.forecast_verified_receipts([a, c], **self.cfg)["admitted_receipts"], 2)

    def test_tamper_scope_clock_and_duplicate_rejected_atomically(self):
        anchor = signed(self.key, 0, 0, 1.)
        a = signed(self.key, 1, 3, 8.)
        cross = signed(self.key, 2, 4, 8., tenant="b")
        other_stream = signed(self.key, 2, 4, 8., stream="other-metric")
        late = signed(self.key, 2, 9, 8.)
        future = signed(self.key, 119, 120, 8.)
        repeated = signed(self.key, 0, 4, 8., digest="0" * 64)
        wrong_key = signed(Ed25519PrivateKey.generate(), 3, 3, 8.)
        off_grid = replace(a, received_epoch=a.received_epoch + 1)
        off_grid = replace(off_grid, signature=self.key.sign(vf.receipt_statement(off_grid)))
        # Distinct first record prevents identity checks accidentally hiding
        # actual signature failures on mutated fields or alternate verifier.
        for bad, expected in (
            (replace(a, value=9.), "unverified receipt signature"),
            (replace(a, signature=b"z" * 64), "unverified receipt signature"),
            (wrong_key, "unverified receipt signature"),
            (off_grid, "outside declared calendar"),
            (cross, "scope mismatch"), (other_stream, "scope mismatch"),
            (late, "outside declared calendar"), (future, "outside declared calendar"),
            (repeated, "duplicate slot"),
        ):
            with self.subTest(expected=expected), patch.object(vf, "DelayedOnlineRaw") as constructor:
                with self.assertRaisesRegex(vf.ReceiptAdmissionError, expected):
                    vf.forecast_verified_receipts([anchor, bad], **self.cfg)
                constructor.assert_not_called()
        for bad in (replace(a, value=True), replace(a, value=float("nan")),
                    replace(a, received_epoch=a.observed_epoch - 1),
                    replace(a, step_seconds=True), replace(a, outcome_sha256="not-a-hash")):
            with self.assertRaises(vf.ReceiptAdmissionError):
                vf.receipt_statement(bad)

    def test_missing_future_and_cap(self):
        early = signed(self.key, 0, 1, 0.)
        no_point = vf.forecast_verified_receipts([early], **self.cfg)
        self.assertEqual(no_point["state"], "insufficient")
        observed_zero = signed(self.key, 117, 119, 0.)
        with_zero = vf.forecast_verified_receipts([early, observed_zero], **self.cfg)
        self.assertEqual(with_zero["state"], "point_only")
        self.assertTrue(all(point == 0. and lo is None and hi is None
                            for point, lo, hi in with_zero["horizons"].values()))
        self.assertEqual(no_point["last_admitted_receipt_epoch"], early.received_epoch)
        self.assertEqual(no_point["last_evaluation_tick"], FIRST + 119 * CADENCE)
        for bad in (dict(slots=501), dict(slots=True), dict(period=71), dict(step_seconds=True),
                    dict(max_delay=25), dict(verifier_pin=None), dict(lower_bound=True)):
            with self.assertRaises(vf.ReceiptAdmissionError):
                vf.forecast_verified_receipts([], **(self.cfg | bad))
        with self.assertRaises(vf.ReceiptAdmissionError):
            vf.forecast_verified_receipts([observed_zero] * 121, **self.cfg)
