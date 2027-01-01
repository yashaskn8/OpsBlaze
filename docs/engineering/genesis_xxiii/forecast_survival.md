# Longitudinal discrete-time survival qualification

Offline research, no product or release change. No June 2026 telemetry or
outcomes used for fitting, feature selection, tuning or April inference.

## Prespecified mechanism

Previous HGB ranks a row as an undifferentiated three-day failure risk using
one January slice; model-conditional rank fusion did not show stable gains.
The new trial changes its statistical target and training population. This
is a conditional daily hazard model over the observed risk sets, trained on
four already-exposed nonoverlapping earlier calendar panels: Jan 1–20,
Nov 17–30 and Dec 18–31, 2025, and Feb 10–23, 2026. Each earlier compressed
member matches its previously published full digest. The initial January
baseline HGB is reproduced with exact digest
b8c81667bec39e5052dbaeeaf60ebd38bfc131c80574629cba358fae78eb0a22.

For each calendar issue origin (only observations before the first recorded
failure of its model epoch), make conditional person-period outcomes at
future day offsets 1, 2 and 3. A period is usable only if all days through
that offset are actually present in the same epoch, the offset is not beyond
the first observed failure, and the endpoint represents a known at-risk
observation. Stop at an observation gap, administrative right censor or first
recorded failure. Partial follow-up still contributes earlier known risk
periods; it must not generate later false healthy labels. An observed failure
following a gap can remain positive in the original three-day *evaluation*
endpoint without supplying a fabricated continuous training risk period.

Keep all positive hazard periods; sample each negative person-period with
fixed probability 0.025 using declared per-training-panel seeds 2301–2304.
Do not add serial identity to the predictive inputs. Fit one fixed-depth
histogram-boosted discrete hazard classifier (depth 5, 120 iterations,
learning rate .065, regularization 5, seed 23) to 49 prior base covariates,
29 already-qualified bounded seven-day observation/activation/reset features
and conditional hazard-day index. Remove the arbitrary panel-entry history
age and cumulative growth-to-panel-start features. All covariates derive
from the issue-date information only, including each conditional hazard
prediction. Correct sample odds by the negative sampling fraction, then
compose the three conditional hazards:

    h_k = (p_k * 0.025) / (1 - p_k + p_k * 0.025)
    three_day_risk = 1 - product(1 - h_k for k = 1,2,3)

This is a model-based ranking estimate, not independently calibrated
survival probability or a physical root-cause classification. The case
control correction is algebraic for the sampling assumptions; it cannot
correct an inaccurate learner or informative censoring.

## Actual holdout / workload protocol

Independent evaluator stages only April 1–21, 2026, from the official
[Q2 archive](https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q2_2026.zip)
listed by [Backblaze](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data).
Pre-roll April 1–7 supplies the seven-day history and charges every alert.
Target first failures April 8–21, including the final three follow-up dates;
both incumbent and survival model receive same available history.
The new dates are after every training panel and do not overlap the June
study. The evaluator runs independently of fitting/selection.

Primary comparison: survival-risk renewal versus the existing hybrid using
**exactly the incumbent threshold's realized issue count per calendar date**,
not a new threshold or a look at test outcomes. Fixed 0.5 per 1,000 origins
daily quota is a separate secondary comparison. Every pre-boundary warning
is charged; a legitimately warned prior-window failure does not become a
target hit or a known false warning. The complete denominator includes
target failures with unavailable origins and all verified/unresolved
warning states. A tiny apparent gain or a gain at a different workload
does not justify default activation.

Predeclared source identity
95a6d91e4e1291c02d8a55c4286685f6355d52c0a0568fee39a5cf7c4f56333d.
One local one-thread fit-and-score process writes immutable training source,
count, method and model fingerprints. It refuses a stale gate and waits
for the independent evaluator to verify the frozen identity; only the exact
digest supplied in the evaluator's gate lets the process access the staged
April cache. This avoids redundant expensive refits. It provides independent
outcome/ledger verification within the team, not independent new model
training, and is not a third-party trial. A timeout preserves the freeze and
does not produce a claimed holdout result.

Four authored functional checks passed: person-period censor/gap geometry,
partial follow-up, complete positive retention, case-control odds correction
and survival-product arithmetic, and invariant bounded covariates under
future/too-old perturbations. These do not measure natural forecast accuracy.

## Mandatory red-team correction before any April open

The first candidate was rejected by an authored literal-enumeration oracle
on 144 randomized missing-date and model-epoch populations: only 123/144
exact risk sets and 143/144 valid sampled subsets. All 144 positive sets were
retained. Root cause: clamping row+k to the last physical array position
before checking its calendar date can incorrectly make a missing intermediary
day look like complete follow-up at the final device boundary. The initial
training run was interrupted (exit 130) after extracting the historical four
risk sets and before freezing a fitted candidate. No April labels, scores,
thresholds or outcomes were read, and this fit was not published.

A strict un-clipped physical endpoint condition now prevents that unsupported
negative. Re-running the same 144 disclosed panels exactly matched all
22,150 enumerated observed periods (1,391 positive hazard periods), and
144/144 retained all sampled positive periods with only valid negative
subsets. The older frozen three-day cohort helper has an analogous potential
clipping problem at the end of its source array. The new offline matched
evaluator contains a narrow correction that changes only an unsupported
clipped negative to unresolved for **both** model comparators; observed dated
failure positives remain intact. The independent evaluator still verifies
the actual calendar labels. Older frozen results and their source files
remain untouched. An explicit three-row example with days 0,2,3 confirms
the defect and correction. Five focused test methods pass; a test-import
omission during preparation was corrected and rerun. No natural forecasting
accuracy gain follows from these proofs.

Previously predeclared failed source identity:
95a6d91e4e1291c02d8a55c4286685f6355d52c0a0568fee39a5cf7c4f56333d.
Corrected pre-outcome source identity:
854f2dc9f79a26944c445f2301f5e8b2d03f990746b77d592dddcff3fb5e0faf.
[Failed stress result](survival_riskset_failed.json) · [Corrected stress result](survival_riskset_oracle.json).

The expanded oracle also independently enumerated strict three-day evaluation
labels (physical complete follow-up, plus a dated observed failure within the
horizon even if intermediate dates are missing): 144/144 exact synthetic
panels, 12,366 evaluated origins. This is separate from training's conditional
risk-period completeness contract.

The corrected fitter reverified the exact original HGB and extracted the
following sampled risk sets before fitting the new candidate:

| Older panel | Sampled person-periods | Positive hazard periods |
|---|---:|---:|
| January 2025 | 411,390 | 593 |
| November 2025 | 303,294 | 266 |
| December 2025 | 304,751 | 56 |
| February 2026 | 305,119 | 370 |
| Total | 1,324,554 | 1,285 |

Positive hazard periods are repeated conditional-origin opportunities, **not**
1,285 unique failures. The actual model fingerprint and evaluation outcome
are separate artifacts; extraction alone establishes no prediction gain.

Corrected final fit is frozen at model digest
b9ab95475fc321d1bc3f1ebeedc0ec0f672283c1a92ff00cdeb7070336258e11.
[Complete model/source/training freeze](forecast_freeze.json) SHA-256
5b9ea799ad70dd60dfce903804931ca9c323977142ad8885d240a832dbe6e178.
It includes 52,958,536 observed pre-sampling hazard periods across the four
historical panels and all per-offset counts. The process waited for
independent evaluator gate after recording this immutable identity.

## Fresh chronological April result

The independent evaluator checked the exact frozen candidate/source, all 62
earlier training day member identities and 21 new source members, then unlocked
the gate. The process exited successfully after the complete actual held-window
run. The estimator was fitted only once after correcting the earlier failed
fit; numerical work used one BLAS/OpenMP thread. The corrected complete fit
took approximately 3.5 minutes; the full gated multi-offset evaluation about
9 minutes. Per-process peak memory was not independently instrumented.
The compact new source cache was about 138 MiB; no full quarterly ZIP
download was necessary. Source telemetry, row-level ledgers and serials are
not published.

Population: 7,283,679 actual drive-days, 416 first observed failure epochs in
the full 21-day panel, 308 target failures from April 8–21 (248 with eligible
origins). The exact forecast-origin ledger contains 746 positive,
6,222,024 known-negative and 14,951 unresolved entries. All pre-roll issue
costs are included. Target unconditional opportunity ceiling is
248/308 = 80.52%; no performance claim exceeds this boundary.

| Method | Actual issues | Pre-roll issues | Target failures warned / 308 | Known false | Unresolved | Prior-window positives |
|---|---:|---:|---:|---:|---:|---:|
| Legacy | 4,469 | 2,550 | 52 | 4,157 | 239 | 21 |
| Matched risk renewal | 4,469 | 2,550 | 68 | 4,151 | 227 | 23 |
| Matched hybrid | 4,469 | 2,550 | 63 | 4,160 | 225 | 21 |
| **Matched survival** | **4,469** | **2,550** | **84** | 4,101 | 255 | 29 |
| Fixed risk renewal | 3,109 | 1,206 | 67 | 2,825 | 201 | 16 |
| Fixed hybrid | 3,109 | 1,206 | 56 | 2,837 | 200 | 16 |
| **Fixed survival** | **3,109** | **1,206** | **83** | 2,785 | 222 | 19 |

At the same actual per-date incumbent workload, the prespecified comparison
against hybrid was 63/308 → 84/308 (20.45% → 27.27%), a **+6.82 percentage
point gain** (38 gains, 17 losses; paired event-bootstrap interval
[+2.27,+11.36] points). Against the stronger risk-renewal comparator,
68/308 → 84/308 (22.08% → 27.27%), **+5.19 points** (34 gains, 18 losses;
[+0.65,+9.74]). The separate fixed-budget comparisons are 56 → 83 versus
hybrid (44 gains,17 losses; [+3.90,+13.64] points), and 67 → 83 versus
risk renewal (36 gains,20 losses; [+0.32,+10.06] points). The matched survivor
lead-day counts were 29 / 25 / 30 (one/two/three days), versus strongest
matched risk renewal 19 / 24 / 25. Target lower precision nevertheless
remains only 1.88% at 4,469 issues and 2.67% at 3,109 issues. The reduction
in observed known false warnings coexists with an increase in unresolved
warnings and must not be treated as an equal reduction in actual failures.

These paired event bootstrap intervals exclude zero in this single historical
test window; they do not account for all possible dependent device/model
or calendar clustering or multiple comparisons. This is a material
scoped improvement in warning coverage on a procedurally held-out
chronological population, not a universal guarantee or proof of a commercial
alerting product. April is now exposed for future work, and further new
date replication is required. **No production activation.** Independent
raw issue-ledger adjudication is delivered separately. Aggregate
[April receipt](forecast_april.json) SHA-256
6fdc1c501f083c3ff42b8a67d6004dcd4a3374cbceee61417a467396bfe717ef.
