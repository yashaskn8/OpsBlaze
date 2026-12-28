"""Synthetic local decision-contract witness, never field accuracy evidence."""
from dataclasses import replace
import hashlib
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.evaluation.security_model import FEATURES
from backend.verified_learning import (
    AdjudicatedOutcomeSample,LearningGovernanceError,adjudication_statement,
    train_and_publish_verified_model,validate_training_corpus,
)


def row(prefix,i,label,x):
    identifier=f"{prefix}-{i}"
    return AdjudicatedOutcomeSample(identifier,"lab",dict.fromkeys(FEATURES,x),label,"lab-reviewed",
                                    True,False,hashlib.sha256(identifier.encode()).hexdigest())


def split_digest(rows):
    """The exact signed split format; does not bless duplicate outcome identity."""
    contents={"schema":"security-deviations-v1","features":FEATURES,"tenant":"lab",
              "rows":[vars(s) for s in sorted(rows,key=lambda x:x.sample_id)]}
    return hashlib.sha256(json.dumps(contents,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def gate(directory,training,validation):
    reviewer=Ed25519PrivateKey.generate()
    signature=reviewer.sign(adjudication_statement(split_digest(training),split_digest(validation)))
    return train_and_publish_verified_model(
        directory=directory,tenant="lab",revision=1,generation=1,train_samples=training,val_samples=validation,
        protected_holdout_ids=set(),authority_key=Ed25519PrivateKey.generate(),publisher_key=Ed25519PrivateKey.generate(),
        custodian="lab",now=100,adjudicator_pin=reviewer.public_key(),adjudication_signature=signature,
    )


@pytest.mark.parametrize("conflicting_label",[False,True])
def test_new_sample_id_cannot_represent_the_same_adjudicated_outcome_twice(conflicting_label):
    rows=[row("train",i,i%2,2.0 if i%2 else -2.0) for i in range(12)]
    duplicate=replace(rows[0],sample_id="alias",label=int(conflicting_label))
    with pytest.raises(LearningGovernanceError,match="duplicate_outcome_provenance"):
        validate_training_corpus(rows+[duplicate],tenant="lab",protected_holdout_ids=set())
    accepted,_=validate_training_corpus(rows,tenant="lab",protected_holdout_ids=set())
    assert len(accepted)==12  # same features for distinct reviewed outcomes are valid


def test_signed_pseudoreplication_cannot_turn_rejected_unique_outcomes_into_release(tmp_path):
    training=[row("train",i,i%2,2.0 if i%2 else -2.0) for i in range(12)]
    validation=[row("val",i,i%2,2.0 if i==1 else -2.0) for i in range(10)]
    unique=gate(tmp_path/"unique",training,validation)
    assert not unique["published"]
    assert unique["val_metrics"]["f1"]==0.3333
    assert unique["baseline_val_f1"]==0.6667
    assert not (tmp_path/"unique").exists()
    # Independent signature is genuine for this exact synthetic split; aliasing
    # the one correct positive cannot turn ten unique outcomes into 34.
    aliases=[replace(validation[1],sample_id=f"val-alias-{i}") for i in range(24)]
    with pytest.raises(LearningGovernanceError,match="duplicate_outcome_provenance"):
        gate(tmp_path/"alias",training,validation+aliases)
    assert not (tmp_path/"alias").exists()
