# Model-conditional longitudinal survival and exact shared-tree inference

**Offline research.** No production alert changes. The April survival study
became an exposed qualified baseline. This study does not fit, rank, tune or
inspect April/June outcomes and does not reuse them as fresh evidence.

## Prespecified mechanism and strong comparator

Repeat the exact corrected discrete-time hazard risk-set training (Jan 1–20,
Nov 17–30 and Dec 18–31 2025, Feb 10–23 2026), with the same authenticated
62 source member digests, historical sampled-risk-set counts, three-day
conditional outcomes, right censoring, deterministic negative sample and
exposure/state features. Reproduce prior model digest
b9ab95475fc321d1bc3f1ebeedc0ec0f672283c1a92ff00cdeb7070336258e11 before
considering the new candidate. The previous survival baseline, not the weaker
legacy HGB threshold, is the matched comparator.

The candidate augments those exact 79 inputs with 12 features:
- Eight observed-channel upper empirical tail scores (SMART 5, 187, 188,
  197, 198, 199, 9, 194), and lower-tail scores for 9 and 194.
- Observed conventional-four-channel missingness bit pattern as a **native
  categorical** feature; supported drive-model category as a second native
  categorical feature, not an ordinal ID.
- Fit tail distributions only from the earlier sampled verified-negative
  risk periods. Inclusive tails handle ties conservatively; a missing raw
  field generates NaN, not a low healthy rank. Require at least 1,000 older
  sampled negative periods for model-specific reference and 100 observed
  values in a channel; otherwise use pooled training-negative reference.
  At most 254 supported model categories by deterministic exposure rank;
  unsupported or newly observed model becomes a missing categorical input
  with pooled reference. No serial identity enters predictive covariates.

The same fixed HGB hazard hyperparameters and conditional survival product
are retained, using native categorical splits and the added tail evidence,
rather than blending another score or changing a test threshold. Raw SMART
channels can be vendor/model-dependent observations, not independently
identified physical failure causes. Sample odds are corrected algebraically;
the output is a risk ranking, not independently calibrated event probability.

## Exact faster inference

A three-day conditional survival score normally traverses every tree three
times, once per hazard offset. An offset-independent tree can be evaluated
once and its identical leaf value added in identical floating-point tree order
to the three offsets. Trees using the delay input still run separately.
Categorical column remapping through the exact fitted sklearn preprocessor
is accounted for. This research optimization is restricted to sklearn 1.8.0
binary HGB, uses the same native tree predictor and loss probability function,
and checks bitwise native parity for all three hazard values and final
float32 cumulative risk on 4,096 sampled earlier training rows for each
fitted model. If equality is absent, use ordinary three-pass native
prediction. Timing is measured on those identical rows; it is not a
projected full-fleet speed claim.

Four local authored tests passed: exact inclusive tied-tail arithmetic,
explicit missing and unsupported-model backoff, bitwise native probability
parity in plain HGB and categorical-remapped HGB with unknown and missing
categories (including actual delay-dependent trees). The separate evaluator
establishes further independent oracle scope.

## Fresh chronological source and issue budget

The evaluator verified from the official [Backblaze Q3 ZIP](https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q3_2026.zip)
listed on [Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data)
that August 4–20, 2026 is available. Exactly 17 daily members are reserved
before outcome scoring, not an opportunistic May fallback. Seven pre-roll
days (August 4–10) establish available bounded history; target first failure
dates August 11–20, including the final three follow-up dates. This is
nonoverlapping and later than every previous study/training cohort.
Both models get the same authentic feature horizon, three-day expiry,
risk-only queue and fixed 0.5 actual daily issued warnings per 1,000 eligible
origins. All pre-roll warnings cost capacity; only target-window failures get
target hit credit. Count all target events, including those without eligible
origin, and retain unknown outcomes. Compare paired per-event gains/losses
at exactly matched actual issue-day counts, not nominal rates or across
different months.

Original source predeclared SHA
65fcf402710366497252d4dad289680a659b7ee3b251521b80c07c25d8fb3940.
The fit process writes immutable exact model/reference fingerprint and
historical receipt, plus actual optimizer parity/time. It waits for the
independent evaluator's exact digest gate before opening any new outcomes.
No untrusted model deserialization or subject-informed tuning. The earlier
environment was recreated, but the 62 private older daily files were
restored and hash-checked. Exact numerical environment: NumPy 2.3.5,
SciPy 1.17.0, sklearn 1.8.0, PyArrow 25.0.1. One requested numerical thread.

A fifth authored control perturbs every positive training period's observed
raw values by a large amount and requires the negative-only reference
fingerprint to remain identical. It passed. Exact historical extraction
reproduced all previous 1,324,554 sampled risk periods and 1,285 positive
hazard periods (not unique failures). The original survival estimator was
refit and matched the preceding published strong digest exactly.

## Actual fitted runtime qualification (prior to August score)

The exact April survival baseline digest reproduced. The new trained
candidate digest is
b0d66c76c144638deb79d22f648cd3f3c8f1a0fc72fb007c994b38ca93153a23,
with model-relative negative-reference digest
13ee848a73a7e52716ee8928bce3fc117d8bb6b54ebfa246a922454b0c278792.
[Actual model/source/runtime freeze](forecast_freeze.json) SHA-256
465e42ec00bc0d831ed57189c2252234f0eceb2b69a970dbe26fa040d2e1beda.
Combined historical risk-set extraction, baseline refit, reference,
candidate fit and parity validation took **223.999 seconds**, one requested
numerical thread. Both fitted models matched all 12,288 native hazard
values and corresponding 4,096 final float32 cumulative risks **bitwise**.
Baseline had 20/120 delay-dependent trees; candidate 8/120. On this matched
4,096-row check the baseline native/optimized elapsed times were
0.1001015/0.0912287 seconds; candidate native/optimized
0.1918281/0.0838932 seconds. The full-population elapsed time is separately
measured. These timings are one laboratory pass, not an independent
operational latency SLA.
