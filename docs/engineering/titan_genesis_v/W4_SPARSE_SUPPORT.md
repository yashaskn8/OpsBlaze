# W4 | Sparse witness preservation (offline opt-in)

## Reproduced source defect

The unchanged [historical scalar bridge](../../../backend/evaluation/multivariate_residual.py)
requires the ceil(sqrt(number of channels))-th largest causal residual score.
Its agreement gate therefore discards *every* singly deviating channel when
the other channels score zero. In the actual implementation, four channels
each observe 1.0 for 96 observations; exactly one then stays at an offset of
0.1, 1, 10, or 100,000,000 through observation 239. All 240 bridge scores are
exactly zero in each of the four runs. Two concurrently deviating channels
produce a positive score immediately. The same [scalar detector](../../../backend/evaluation/causal_streaming.py)
maps the first observation of 1 and 10^20 above a quiet zero reference
to identical impulse scores 25 and updates its reference on the subsequent
observations. These are mechanistic counterexamples, not detection-rate
results from an event population or evidence that a particular field incident
had only one sensor symptom.

## Correction

[Separate opt-in code](../../../backend/evaluation/sparse_support_bridge.py)
keeps three evidence channels: maximum continuous nonconformity, the historical
square-root rank as a dense control, and count of exact-reference constant
support breaks. For variable channels, robust fit-only median and
median/quantile/span dispersion give continuous `log(1 + |x-median| / scale)`
without clipping. A stable log-domain calculation avoids overflow. For a
constant channel there is no estimated noise distribution: absolute declared
comparison tolerance, or exact supplied representation by default, yields
categorical support evidence, not an invented enormous z-score. Integer
values outside exact binary64 representability are rejected, not silently
coerced into a quiet constant. No query value updates a reference or cutoff.

All heads are made comparable with fit-only head location/dispersion; a
separate normal-group calibration takes the joint maximum over each complete
nonoverlapping block at a fixed 95th percentile (higher order-statistic
method). The same rule separately calibrates the three ablations. A sparse
signal can now enter actual joint evidence without an uncorrected independent
OR over channels. The calibrator requires at least three groups, >=16 rows
per group and >=20 complete blocks, keeps group boundaries, explicitly reports
tail rows and rejects incompatible widths or oversized arrays. Group
independence, sensor semantics, cadence, tolerances and normal labels must
still be source-adjudicated. Correlated blocks/group drift invalidate formal
95% false-positive interpretations; a frozen reference may over-refer a
legitimate regime shift.

The query path abstains on any incomplete roster at the caller's receipt-time
mask. It does not inspect excluded cells, does not treat unavailable as
normal, and preserves the explicit assessable mask alongside empty alerts
and NaN evidence. Upstream adapters own receipt-clock correctness. The method
is a point evidence bridge, not an event scheduler or drift estimator. It has
no silent-period inference, operating-context guarantee, alarm hysteresis,
authorization or response activation.

Seven focused tests validate the exact incumbent singleton false negative,
dense control, non-saturating amplitude, persistent categorical witness after
4,094 anomalous rows, unavailable receipt exclusion, finite values at
extreme scales, group/calibration bounds, integer identity and channel-order
invariance. Four original streaming controls also pass. Import-impact
analysis reports only the new test importer, no cycles. No runtime or
historical detector call changed; no benchmark score, production promotion
or coverage improvement is claimed. Prior UCI CalIt2 and EnAS rejection
artifacts remain unchanged.

## Metadata-only fresh technical source lead, not admitted

RES, on behalf of TRIG, releases the [Hill of Towie v2.1.0 archive](https://zenodo.org/records/22662930)
under CC BY 4.0; DOI 10.5281/zenodo.22662930. The record describes 21 commercial
Siemens turbines and 10-minute SCADA plus alarm logs. The UTC timestamp marks
the end of the measurement interval, not its beginning. The smallest complete
SCADA+alarm year artifact advertised is `2026.zip` (January through April,
554.0 MB compressed, listed MD5 `42a2264187912ca63214bacfbc8d4905`); other
year archives are 1.4–1.6 GB or 1.0 GB in earlier partial versions. The
[official publisher analysis repository](https://github.com/resgroup/hill-of-towie-open-source-analysis)
uses those year archives, not an independently pinned per-sensor release.
The 19.8 MB shutdown-duration-only artifact is an outcome/proxy and cannot
replace physical predictive features. No smaller suitable official subset
was established. Do not fetch third-party pre-cleaned or outcome-selected
subsets.

This is an in-domain operational lead but **not admitted**. Publisher metadata
advertises an alarm-fields dictionary and category descriptions (dictionary
file 14.9 kB, description CSV 428 B), not independently proven per-fault
onset labels or closed-world normal periods. Require the independent
custodian to verify alarm code meanings, independent adjudication vs direct
sensor-status echo, exact timestamps/availability, documented healthy
reference, complete chronological coverage, fixed population, and
multiple separately grouped turbines with adequate positive and negative
support before any access/score. The Jan–Apr 2026 turbine-control experiment
and shared meteorology are substantive common causes; do not treat turbines
as independent facilities or remove affected windows after outcomes. Explicit
download/decompression and row budgets must be agreed before acquisition.
No raw file, event label or source dictionary was downloaded. Medical ECG
metadata lead was rejected as out of domain for the current operational
campaign. The previous EnAS and OpenStack HTTP 403 decisions are final.
