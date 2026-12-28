"""Internal decision-contract controls, not representative detector-accuracy data."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.evaluation.security_model import FEATURES, load_release, shadow_score_governed
from backend.verified_learning import (
    AdjudicatedOutcomeSample,
    LearningGovernanceError,
    adjudication_statement,
    train_and_publish_verified_model,
    validate_training_corpus,
)


def row(prefix, index, a, b):
    identifier = f"{prefix}:{index}"
    values = dict.fromkeys(FEATURES, 0.0)
    values.update(failures=a, denials=b)
    return AdjudicatedOutcomeSample(identifier, "test", values, index % 2, "reviewer",
                                    True, False, hashlib.sha256(identifier.encode()).hexdigest())


class ShadowValidationParity(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "release"
        self.train = [row("train", i, 2 if i % 2 else -2, -1 if i % 2 else 1)
                      for i in range(12)]
        self.validation = [row("val", i, 2 if i % 2 else -2, -1 if i % 2 else 1)
                           for i in range(12)]

    def run_gate(self, validation, floor=0.5):
        reviewer = Ed25519PrivateKey.generate()
        digests = [validate_training_corpus(split, tenant="test", protected_holdout_ids=set())[1]
                   for split in (self.train, validation)]
        return train_and_publish_verified_model(
            directory=self.output, tenant="test", revision=1, generation=1, train_samples=self.train,
            val_samples=validation, protected_holdout_ids=set(), authority_key=Ed25519PrivateKey.generate(),
            publisher_key=Ed25519PrivateKey.generate(), custodian="test", now=100, baseline_val_f1=floor,
            adjudicator_pin=reviewer.public_key(),
            adjudication_signature=reviewer.sign(adjudication_statement(*digests)),
        )

    def test_signed_metrics_match_replayed_runtime_confusion(self):
        self.validation[:2] = [row("val", 0, -9, -100), row("val", 1, 9, 100)]
        result = self.run_gate(self.validation)
        self.assertTrue(result["published"])
        self.assertFalse(result["promotion_eligible"])
        self.assertFalse(result["effect_authorized"])
        release = load_release(self.output, tenant="test", revision=1, now=101,
                               authority_pin=result["release"]["authority_pin"])
        decisions = []
        for sample in self.validation:
            scored = shadow_score_governed(sample.features, now=101, **release)
            self.assertEqual(scored["state"], "SCORED")
            self.assertFalse(scored["effect_authorized"])
            decisions.append((sample.label, int(scored["probability"] >= 0.5)))
        expected = {name: decisions.count(pair) for name, pair in
                    (("tp", (1, 1)), ("fp", (0, 1)), ("tn", (0, 0)), ("fn", (1, 0)))}
        self.assertEqual(expected, {"tp": 5, "fp": 1, "tn": 5, "fn": 1})
        self.assertEqual({key: result["val_metrics"][key] for key in expected}, expected)

    def test_worse_than_control_does_not_write_release(self):
        val = [row("val", i, 9 if i % 2 else -9, 100 if i % 2 else -100) for i in range(12)]
        result = self.run_gate(val)
        self.assertFalse(result["published"])
        self.assertEqual(result["val_metrics"]["f1"], 0)
        self.assertFalse(self.output.exists())

    def test_unsupported_late_row_cannot_count_as_a_prediction(self):
        self.validation[-1] = row("val", 11, 101, -1)
        with self.assertRaisesRegex(LearningGovernanceError, "outside_shadow_support"):
            self.run_gate(self.validation)
        self.assertFalse(self.output.exists())

    def test_floor_uses_raw_counts_not_display_precision(self):
        self.validation[0] = row("val", 0, 2, -1)
        result = self.run_gate(self.validation, floor=0.92309)
        self.assertEqual(result["val_metrics"]["f1"], 0.9231)  # 12/13, rounded for display.
        self.assertFalse(result["published"])
        self.assertFalse(self.output.exists())
