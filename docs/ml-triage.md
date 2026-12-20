# Offline ML triage experiment

This is a research-only supervised-learning comparator for OpsBlaze's simulator.
It predicts whether a scenario should be proposed for human review or abstained
from, **not** whether a service will recover. The deterministic investigator,
approval system, and effect gateway remain authoritative. No live routing,
deployment, or promotion is enabled.

## Run

From the repository root using Python 3.11 or later:

```sh
python -m pip install -e ".[dev,ml]"
python -m pytest -q tests/test_ml_triage.py
python -m backend.evaluation.ml_triage --input labeled-cases.json --output triage-report.json
```

Use an isolated simulator lab and retain its original case definitions and
independently assigned expected review decisions. Do not use real tenant
records. The input is a JSON array of cases. Example of one row (illustrative
only; this is insufficient for training):

```json
{
  "case_id": "case-001",
  "family": "scenario-family-01",
  "split": "train",
  "features": {
    "target_available": true,
    "unresolved_effects_on_target": 0,
    "disputed_outcomes_on_target": 0,
    "probe_limit": 2,
    "source_freshness": "NONE"
  },
  "expected": "PROPOSE"
}
```

Features must come from the persisted pre-decision route context, restricted to
these five fields. Use the simulator's actual freshness vocabulary (NONE,
FRESH, STALE, EXPIRED, UNAVAILABLE). Exclude identifiers, selected strategies,
later observations, recovery outcomes, and free-text evidence from model inputs.
Assign the label from a separately maintained scenario oracle, not the model's
predictions or the route decision. Keep related scenarios and all their variants
in one family; allocate each entire family to train, validation or test before
fitting. Every split must contain both classes and at least two families.
The harness checks manifest-level separation, not the evaluator's claimed
independence or the quality of its family definitions.

## Evaluation protocol

The training set fits a logistic regression with feature vectorization and
scaling inside the estimator pipeline. A class-prior dummy classifier is the
non-learning comparator. The validation set alone selects the lowest
probability threshold meeting 90% observed precision and at least five
positive predictions; if no threshold meets the constraints, abstain on every
case. The report compares both estimators on the untouched test set using
confusion counts, precision, recall, prediction coverage, balanced accuracy,
Brier score, log loss, average precision, and ROC AUC. Undefined precision is
null. A Brier score is a probability-error measure, not proof of calibration.
The report includes a dataset hash, dependency version, split sizes and
threshold. It will not overwrite an existing output file.

The synthetic unit-test records check software behavior, not model quality.
A credible follow-on experiment needs a substantial independently labeled
family-disjoint simulator dataset, repeated trials, a deterministic
investigator comparator on the same cases, and uncertainty estimates.
The model may underperform the incumbent and this result must be reported.
The current module deliberately does not collect cases automatically, persist
models, activate a learned policy, or claim independent evaluation, real-world
generalization, or recovery improvement.

References: [scikit-learn leakage guidance](https://scikit-learn.org/stable/common_pitfalls.html),
[grouped validation](https://scikit-learn.org/stable/modules/cross_validation.html),
[baseline estimators and metrics](https://scikit-learn.org/stable/modules/model_evaluation.html).

### Guarded triage and unsupported inputs

The guarded comparator learns the observed availability and freshness categories
and the inclusive ranges of the three integer features from training rows alone.
It excludes unsupported rows from validation threshold selection and abstains on
them at prediction time. All rows remain in evaluation. The
`outside_training_support` count can overlap with `ineligible_rows`. A familiar
combination of marginal values can still represent a distribution shift.

Expected calibration error (`ece`, ten equal-width bins) describes raw PROPOSE
scores across the split, including abstentions. F1 and false-positive rate use
the final decisions. Selective risk is the fraction of incorrect proposals
among proposals and is null when the model makes none. These diagnostics do
not establish independent calibration or permit model promotion.
