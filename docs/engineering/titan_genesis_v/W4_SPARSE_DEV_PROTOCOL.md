# Sparse-support bridge: prespecified synthetic developmental falsification

This is a **new controlled development panel** only, not another hidden or
previously graded dataset. Existing anomaly receipts, CalIt2, OpenStack and
EnAS decisions are untouched; no historical holdout labels, arrays or scores
are inputs. No clinical, production, or fresh real-world accuracy claim.
Freeze generator, algorithms and judge before running. No post-outcome
selection or parameter/threshold changes; publish all controls regardless of
winner. The source module remains an opt-in research candidate.

## Population and immutable information

12 simulated monitoring environments, 12 channels (10 varying and 2
reference-constant digital-state channels), distinct deterministic environment
parameters, seeded once with PCG64 seed 202612294. A common colored load,
channel-local colored noise with occasional heavy-tailed tails, periodic
operation and legitimate shared load transitions generate normal samples.
Engineering scales and offsets vary by channel and environment, not by true
event label. For every environment: one contiguous independent normal fitting
run of 1,536 samples (three chronological 512-slot reference blocks), three
separate 512-sample normal calibration captures, and two independent 384-row
development captures in each of 10 scenarios. Fit and calibration data have
no injected fault. Reference blocks are not independent installations.
Each capture reinitializes stream-dependent state. Evaluation records are fully
available here; missingness remains separately assessed in the source
mechanism controls. No operational seconds or wall-clock latency is implied.

Three wholly negative scenarios: normal, legitimate common load drift, and
legitimate single digital-state reconfiguration without a context signal.
Seven positive scenarios: weak singleton level change, short strong
singleton pulse, distributed mean shift, correlation/mechanism disruption
with marginal levels retained approximately, gradual singleton ramp,
constant-channel break, and sparse volatility burst. Signs, channels,
starts (within [96,191]) and durations are drawn by frozen code; every case,
including false alarms in ambiguous legitimate reconfiguration, counts.
There are 240 captures, 168 events and 92,160 evaluation slots. No cherry
picking environment or waveform and no thresholds trained on event windows.

## Matched controls and calibration

Candidate frozen joint sparse/dense/constant score and its separately calibrated
sparse, dense-rank and categorical-support heads (one shared fit). Strong
legacy controls: exact scalar bridge, normal subspace marginal, dual Huber,
multivariate quad, fixed and adaptive fast conditional reference and Genesis
IV score. Historical score algorithms remain unchanged. Quad/IV internal score
normalization receives first normal calibration capture; outer alert threshold
receives scores from all three separately reset chronological calibration
captures. IV refit cost is counted when invoked. Every other score head can
use the same 1,536 and 3×512 normal inputs. No concatenation across separate
captures for causal forecast histories. In particular, the incumbent scalar
bridge has its own per-capture warmup; all injected events start after this
warmup. Each arm uses a fixed matched outer calibration: strict greater than
95th-percentile (method higher) of nonoverlapping 16-slot normal block maxima,
96 complete blocks across all calibration captures.
No hold/release policy, minimum alert duration, threshold fishing, point
adjustment, cooldown or oracle alignment. Candidate joint and ablation
cutoffs are computed by their existing calibrator, not replicated logic.

## Outcomes and adjudication

Count every new rising alert across all captures; one credit if any new start
appears in the injected event interval [begin,end), unmatched in-event starts
duplicates, every distinct outside start false. An alarm active before an event
has no event credit. Aggregate strict event F1=2·hits/(all starts+event count),
precision, recall, false starts, duplicates, point F1/FPR, mean per-environment
average precision (environment-local scores; never pool incompatible raw scales),
worst environment event F1 and per-scenario outcomes. For strongest event-F1
comparator (lexicographic tie), report paired 2,000 complete-environment
bootstrap (seed=202612295) delta F1 interval and first-start delay in samples
on common hits, plus separately missed events. Include fit/cal CPU, scoring
CPU and p50/p95 384-row request wall timing. Shared candidate/ablation cost
must be explicit. Whole-process peak RSS is not per-method allocator cost.
Posture is developmental, not pass/promotion. VUS not calculated for this
controlled screen; require VUS-PR, point/strict event burden, resource budget,
fresh independent environment transfer and independent custodian review for
later real evidence. Reject candidate superiority when strongest control wins;
tradeoffs are informative even if absolute stretch criteria fail.

## Why the negative controls matter

True and benign state changes can be observationally identical without external
context. Constant support novelty therefore cannot certify an incident. A frozen
static detector may over-alarm on legitimate load drift and miss pure dependency
failure; adaptive conditional, rank, and marginal methods must be allowed to win.
The panel tests these weaknesses rather than manufacturing only isolated
changes known to favor the new method.
