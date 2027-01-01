# Additional source telemetry rather than another ranker

Offline research; preserve strongest existing survival model and no production
alert change. The August and September alternative rankers were rejected;
competing observation hazard improved March by only one target warning
without compelling paired superiority. Those already assessed populations
are not training or tuning inputs here.

## Root cause and evidence rationale

The existing compact acquisition projection has only eleven raw SMART
attributes (5,9,12,187,188,192,193,194,197,198,199). It cannot create missing
read/seek/spin retry, reallocation events, end-to-end and workload channels,
or vendor-normalized interpretations of the observed raw registers.
[Backblaze's own SMART telemetry explanation](https://www.backblaze.com/blog/hard-drive-smart-stats/)
discusses both raw and normalized measurements, and
[its failure discussion](https://www.backblaze.com/blog/what-smart-stats-indicate-hard-drive-failures/)
distinguishes frequency/temporal behavior, incomplete manufacturer coverage,
and operational withdrawal from recorded failure. These source facts support
testing more actual observations, not claiming that omitted fields have
already been shown to explain the earlier candidate's losses. The earlier
September paired ranker did not have these additional observations or
actual physical failure-mode labels; its training ordering gains did not
transfer to issued warning recall.

Early actual enriched training projections show additional observations do
exist: over 6.438m earlier source rows, raw+normalized SMART1 coverage 99.76%,
raw+normalized7 98.90%, normalized5 99.26%, normalized197 97.21%,
normalized198 99.16%, raw196 64.47%, raw240 64.25%, raw241/242 41.33%.
These are aggregate observation-availability facts, not forecasting gain.

## Predeclared richer source and causal input contract

Reproject the same exact older 62 authorized training member byte ranges from
the official public [Backblaze source](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data),
checking each compressed member SHA against its earlier frozen source identity
and CRC before committing private per-day Parquet + manifest. No other old
assessment dates and no new paid data/services. These transfers are necessary
to obtain actual omitted columns, not another identical raw cache.
Use two range-download workers. The source projector retains exactly the old
baseline fields and adds:
- Raw SMART 1,7,10,184,189,196,200,240,241,242;
- Normalized SMART 1,5,7,10,187,188,197,198.

Do not infer a physical fault class or universal vendor threshold from the
attributes. Missing/invalid measurements remain explicit -1 at ingestion;
the compact float32 representation is not exact large-integer counter
arithmetic. Empty or unavailable source fields remain missing, never quietly
healthy. Extra channels are projected with actual availability.

Each additional channel provides eight values: observed level (raw log1p
or normalized /100), missing indicator, exact-calendar same-epoch observed
1-/3-day signed differences with explicit lag-availability flags, own bounded
extremum excursion (raw rise above earlier minimum or normalized fall below
earlier maximum), and count of contiguous individually observed intervals
up to seven days. Gaps/missing/model epoch changes stop the extrema history;
no future values or measured physical failure cause enter a feature. This adds
144 source-backed features to the exact prior 79 discrete survival inputs.

Candidate uses identical frozen sampled conditional hazard risk sets,
hyperparameters and survival-product scoring as the previously strongest
qualified model, not increased tree depth/iteration count. Baseline must
reproduce exact earlier estimator digest. The meaningful architectural
intervention is actual richer physical telemetry and explicit longitudinal
observation, not another score blend. The new feature channels are not a
claim of sensor-universe completeness or calibrated failure probabilities.
Both model inference paths must pass native bitwise parity before using
shared-tree inference; otherwise ordinary native predictions.

## Fresh holdout and privacy

July4–20 2026 is pre-reserved within the official Q3 ZIP (after all
historical fitting dates, before previously exposed Aug/Sept and
nonoverlapping all previous evaluation). Seven-day pre-roll July4–10, target
July11–20 with three last days of follow-up. W6 independently obtains the
same expanded projection from exact source member ranges and seals it from
fitting. Both models get the same eligible origins, fixed actual 0.5 issue
slots per 1,000 origins per date, three-day cooldown, risk-only dispatch,
all pre-boundary charges, and target first observed failure census with
no-origin failures retained. Unknown warning outcomes not counted healthy.

Prefit acquisition source SHA
63be41c600a97586971a3e2706d55d1fa4e78989b1750511f23c18a2dfc973fd.
Prefit candidate source SHA
1f54c3e04e14e9ee9a0560be4a7a41d12d033ce982d3f6cc2fc1e3128e250cf1.
One historical-only fit process waits for complete manifest/hash-checked
older panels while remaining bounded downloads run. No July file is opened
until actual model/source freeze and W6 exact evaluator gate. Raw source
telemetry, serial IDs, fitted model binaries, per-record feature arrays,
private projection manifests and row-level ledger indices remain private.
No public claim of natural accuracy without independently checked actual
held-out alert outcomes.

## Authored source and feature checks

Three focused tests passed: CRC and SHA-bound synthetic ZIP projection,
exact resume and unchanged old attributes, explicit invalid/null not
healthy, correct normalized/raw direction, causal same-epoch lag/excursion/
missingness and future-boundary behavior. Literal authored separate
expression oracle on 128 randomized panels matched all 1,371,456 new
feature values (9,524 origins × 144 features), within float32 tolerance
(max absolute error 9.49e-7), including epoch changes and absent days.
[Oracle](extra_features_oracle.py) and [aggregate](extra_features_oracle.json).
These demonstrate mechanism/source feature correctness, not a field score.

## Actual source recovery and execution resource correction

All 62 older expanded daily source members committed successfully,
20,313,103 genuine source rows, 781,307,726 compressed public member bytes,
419,153,588 expanded Parquet bytes. Each compressed SHA matched the previous
frozen historical source; original baseline risk sets for all four panels
matched exactly. Every extra channel had some observed sample values on
each panel. The strong earlier model was actually refitted from the enriched
parser and reproduced its exact prior digest. This is concrete verification
that the additional-source projection did not accidentally change the strong
comparator's input or fitted model.

The first 223-feature candidate fit process was killed with exit 137 after
the baseline exact digest and parity had been verified. Memory availability
returned from roughly 3.6 GiB to 8.8 GiB. This is consistent with a host
memory kill at allocation/conversion/split; host log confirmation was not
available. There was no candidate fit digest, no final freeze, no July read
or field result from that attempt. The complete historical archive was SHA
checked and retained privately before restart.

Execution-only correction before any new holdout access: preallocate exact
disk-backed compact baseline and float64 enriched feature matrix, write
only bounded chunks, validate private checkpoint hashes and old period
counts, and release completed source panels. Reproduce the previous
native sklearn 1.8 stratified validation permutation with its exact
seed and identical input order, writing explicit train/validation arrays
to disk to avoid bulk-memory split copies. The model hyperparameters,
source fields, risk-set labels, sampling, and actual-warning endpoint
remain unchanged. Three separate authored sklearn 1.8 native/explicit
split synthetic controls (13,000 / 14,500 / 16,000 rows), and an independent
coordinator 18,000-row control, produced bitwise identical probabilities
and train/validation score arrays, with identical iteration count.
The actual helper test also passed using disk-backed explicit arrays.
Four local tests now pass.

Initial attempt pre-fit source identity after completion-gated overlap:
1f54c3e04e14e9ee9a0560be4a7a41d12d033ce982d3f6cc2fc1e3128e250cf1.
Corrected memory-execution source identity:
8ccb6a136d2c488ca5ecbdff02929acd603cc427b17974e20e55d6eea73efee2.
Acquisition source remained unchanged. Full raw telemetry, projection hashes,
model identities and checkpoint arrays are private and must not enter Git.
No natural failure metric has been improved or measured by these steps.

The bounded execution actually populated all 1,324,554 sampled
historical person-period rows with unchanged previous risk-set counts.
The complete original-feature and rich-feature arrays were written
chunkwise to verified private disk checkpoints, rather than duplicated
in RAM. The exact strong baseline digest reproduced again. Native
stratified split indices produced 1,192,098 training and 132,456
validation rows, matching pinned sklearn's original split semantics;
explicit disk-backed matrices replace bulk implicit allocation, with
no feature, label or model objective change. A private complete historical
archive was saved and local identity/version/size/hash verified separately.
All source and matrix metadata remains private; a full source/feature
coverage checkpoint is not a natural warning result.

## Actual corrected-model freeze (private receipt)

The memory-bounded run completed its candidate fit, after 396.956 seconds
including exact matrix reconstruction/checkpointing, baseline refit,
disk-backed split, enriched fit and parity. Strong earlier comparator
digest exactly reproduced. On 4,096 older sampled origin rows, both fitted
models matched all 12,288 native hazard probabilities and corresponding
cumulative-risk outputs bitwise. Baseline20/120 delay-dependent trees,
0.107516s native vs0.071924s optimized. Rich candidate7/120 delay-dependent
trees, actual 0.510504s native vs0.178379s optimized. These are one matched
old-data parity passes, not full cohort runtime or accuracy.

The corrected model freeze includes exact private enriched projection and
split identities, actual older evidence coverage, and all prespecified
model/source/risk-set identities. The independent assessor receives the
immutable document before opening its separately staged July data. The
full freeze, fitted model fingerprints, private matrices and raw data are
not public artifacts. No July fit/threshold choice or result has occurred
before this gate.

## Independent held July evaluation: inconclusive, no promotion

All 6,058,242 source rows and 4,984,726 scored origins completed. Historical training ends February; the distinct July panel was sealed before fitting and evaluated only after independent source/model freeze checks. Initial fit process exit137 is recorded; disk-backed feature matrices and an explicit native-equivalent stratified split permitted the same risk-set inputs and estimator hyperparameters to complete without changing model assumptions. The strong baseline was exactly reconstructed. The memory-bounded fit plus matrices/split/baseline/optimization parity took 396.956 seconds; actual evaluation took 374.902 seconds. Independently reconciled full source calendar, all 18 extra observed-field counts, both equal daily warning quotas, cooldown, first-event, lead, censor and paired-hit ledgers. No duplicate first-event credit.

| Held July result | Strong survival reference | Enriched survival |
|---|---:|---:|
| Charged warnings | 2,486 | 2,486 |
| Target failures warned | 39/143 | 43/143 |
| Recall | 27.27% | 30.07% |
| Known false warnings | 2,260 | 2,175 |
| Unresolved warnings | 164 | 240 |
| Prior-window positives | 23 | 28 |
| Lead 1 / 2 / 3 days | 6 / 10 / 23 | 10 / 12 / 21 |

Ten cases gained, six lost, paired 95% interval −2.80 to +8.39 percentage points; improvement is not statistically decisive. Increased unresolved warning share 6.60%→9.65% prevents claiming that reduced known false warnings imply reduced actual errors. Actual observed richer telemetry was available, but that does not identify failure causes or establish superiority. The September historical baseline and rejected candidate retain their original results. No calibration or threshold changes after July outcomes. No deployment or production default promotion. [Aggregate result](forecast_july_summary.json). Exact freeze, raw projections, model identities, full issue ledgers and replay evidence retained privately.
