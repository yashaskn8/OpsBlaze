# Natural failure forecasts: continuous history versus cold restart

Research-only, no production activation. No new fit, feature or threshold
was selected from November, December, or February outcomes.

The prior chronological candidate studied model-specific likelihoods and
failed to establish a substantial effect. The first-day notification surge
in the original short windows, incomplete observations and explicit
one-/three-day lag features suggest an independent problem: clearing
feature memory at study-window entry. A true continuing stream should
preserve recent device history when it genuinely exists, while never
borrowing observations across a model change or inaccessible calendar day.

## Frozen study

Official [Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data)
Q2 2026 published source; exact member byte ranges for June 7–23, 2026.
The evaluator holds the new calendar window separately.

- Pre-roll June 7–9, target first failures June 10–23, including the last
  three dates used only for follow-up. Three days was chosen to initialize the
  existing exact 1-/3-day predictors, without retrieving unnecessary dates.
- Same original January 1–20, 2025 51-feature HGB. The published model digest
  b8c81667bec39e5052dbaeeaf60ebd38bfc131c80574629cba358fae78eb0a22
  must reproduce through local refit before opening the Q2 evaluation
  in the scorer. No extra hyperparameters or retrained risk model.
- Both arms issue the *same* three-day warning policy during pre-roll
  and charge every issue. On June 10 the cold arm restarts feature memory
  (lag values, observed age, exposure-normalized growth). The continuous arm
  retains the pre-roll history. Both keep the same source-local model-epoch
  identity, alert expiry state and all issued warning costs. New epochs,
  unavailable lag days and missing readings obey the existing feature contract.
- Each issue day in **both** arms gets 0.5 issued slots per 1,000 eligible
  origins, floored daily. A fixed cap, not label-dependent threshold tuning;
  compare the exact realized issue count day by day. Primary comparison is
  continuous vs cold under the previous hybrid allocation; risk-only is
  secondary. Every pre-roll warning is charged even if its outcome falls
  outside target dates.
- Credit only distinct first failures occurring June 10–23, including
  pre-boundary issue credit when the issue was one to three days earlier.
  Positives involving a pre-roll first failure are charged and separately
  recorded rather than counted as false or target recall. All observed target
  failures lacking an eligible origin remain in the denominator. Censored
  warning outcomes remain unresolved, not healthy.

This intentionally isolates feature initialization, **not** the additional
effect of resetting notification state, changing the evaluation denominator,
expanding the model, or changing the operational alert budget. Continuity here
means a bounded authentic three-day history, not indefinite sensor retention.

Frozen source SHA e68b467f51d6e0339d0b3d2d776bbf7622c97ee33c2494aef0d0ecff14d612fa.
[Frozen policy and expected model identity](forecast_freeze.json) SHA
d29971b3b1af93175dae75024af4d27a3758ab352d5812e86e2794861d067139 was supplied
to the evaluator before any model evaluation on Q2 outcomes. Only the
independent evaluator runs the exact new date replay. Historical source data
public availability and procedural team separation are not third-party
prospective deployment validation.

## Authored causal controls

Four local test methods passed. Cold input feature memory exactly matched
a physically sliced calendar even with a real model change and absent day.
Changing later sensor values did not alter earlier features or warnings;
both arms share identical pre-boundary scores. Alerts issued the day
before the comparison boundary still enforce three-day cooldown. An explicit
counterexample counts all four notifications (three before the boundary),
one prior-window positive, one credited target hit, one known false and one
unresolved, with two target failures in the denominator: 50% target recall
and 25% lower target precision. Invalid workload and off-census positives
were rejected. These tests establish accounting and causal input semantics,
not natural-failure gain.

A separate authored seeded stress test checks 96 randomized panels with
varying restart boundaries, real model switches, missing sensor values,
calendar gaps and future perturbation. All 96 matched physically sliced
cold features, identical causal prefixes, future perturbation invariance,
identical pre-boundary issue indices and equal realized daily issue counts.
[Aggregate checks](q2_prefix_stress.json) and [reproduction](forecast_prefix_stress.py).
No natural failure predictions were used in those controls.
