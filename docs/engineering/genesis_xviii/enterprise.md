# Genesis XVIII enterprise localization

**Keep the existing defaults.** The strongest new diagnostic result concerns specific Telecom resource faults. The same rule misses operating-system faults and regresses on Banking. Training a source-only model retains some operating-system signal but does not solve transfer. These experiments issue rankings and competing hypotheses only. No result certifies causation, grants access or triggers a mutation.

## Reproduction and scope

The [section protocol](enterprise_protocol.json) and [overall protocol](protocol.json) cover the exposed populations, shared host and frozen route challenge. Use the existing native Windows checkout and scientific dependencies. No downloads or cache writes are required.

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:MKL_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:LOKY_MAX_CPU_COUNT = '2'
.venv\Scripts\python.exe -m scripts.genesis18_enterprise
.venv\Scripts\python.exe -m scripts.genesis18_enterprise_coverage
.venv\Scripts\python.exe -m scripts.genesis18_enterprise_rcaeval
.venv\Scripts\python.exe -m scripts.genesis18_enterprise_network
.venv\Scripts\python.exe -m pytest -q tests/test_genesis18_enterprise.py
```

Required local inputs are the SHA-256-pinned `%LOCALAPPDATA%\OpsBlazeCache\openrca\openrca_inv9.pkl`, three pinned RCAEval v2 feature tables in the adjacent `rcaeval\features` cache, the [original metric and record hashes](../genesis_xii/openrca_results.json), `.venv/g12/openrca`, `.venv/g13/enterprise_data`, `.venv/g14/telecom_extra_traces.json` and the locally retained seed in `.venv/g18/seeds.json`. The code verifies the seed against the public commitment. The [prior acquisition record](../genesis_xiii/enterprise.md) documents the pinned OpenRCA mirror and RCAEval attribution. Only aggregate results are published. Every evaluated panel is now EXPOSED_REGRESSION_ONLY.

## OpenRCA

The [OpenRCA receipt](enterprise_openrca.json) retains the 136 Banking and 51 Telecom incidents. We grouped original records by UTC+8 date in file order and checked each historical component label before sorting chronologically. Inference used a 30-minute reference and the first ten minutes after onset. Both domains have one label absent from the candidate set. Each contributes zero reciprocal rank and a miss at all cutoffs. Component-level panels with observed labels are secondary. The Telecom pod panel has 18 observed labels and 19 total cases. No root identity, fault reason or domain label enters the new feature vectors.

The anonymous representation estimates upward and downward tail changes, robust reference scales, onset contrast, persistence and dispersion. It pools resolutions across matching channels, subtracts common changes, and collapses the resulting vectors into within-incident order statistics. The first peer-pressure heuristic found only 7/51 Telecom and 14/136 Banking roots. It allowed large changes on unrelated channels to outrank direct operational effects.

The subsequent operational contrast bounds CPU changes in percentage points and discounts brief excursions by the square root of temporal support. A fractional drop in active connections or sessions is coupled to increasing login activity by a geometric mean. A binary availability drop provides separate evidence. Link and queue changes provide weaker supporting observations. The maximum of these effects counts correlated alarms once. The contrast uses broad measurement semantics and assumes compatible units. It cannot infer a missing session, establish a retry cause or measure unobserved packet retransmissions. Its design followed inspection of historical faults. It is a retrospective diagnostic result.

### Transfer results

| Method | Telecom / 51 | Banking / 136 |
| --- | ---: | ---: |
| Published strongest reference | 20 | 87 |
| Historical peer order | 8 | 51 |
| Matched invariant trees | 18 | 60 |
| Anonymous trajectory trees | 18 | 59 |
| Unlabelled target rescaling | 16 | 54 |
| Operational contrast | 25 | 26 |
| Operational column added to anonymous trees | 18 | 52 |
| Maximum of normalized source score and squared operational contrast | 28 | 28 |

These are forced top-one rankings with stable tie breaking. Both final rows are exploratory follow-ups after inspecting the operational result. The maximum rule recovers 11/20 OS cases, 10/18 observable Docker cases and 7/12 database cases. No oracle chooses a rule by fault family. The historical 20 and 87 are published aggregate references. Paired comparisons use the re-fitted model only. Unlabelled rescaling uses the complete target feature distribution and is transductive. Anonymous grouping reduces naming dependence, but sensor abundance, availability and measurement units can still identify architectures implicitly.

The coordinator independently checked the operational ranking against the local source measurements. In Telecom it placed the observed database service first in 9/12 cases, the pod first in 16/18 observable cases and the OS node first in 0/20. The historical peer ranking scored 0/12, 1/18 and 7/20 respectively. Including the missing pod gives 16/19. These are the same incidents as the transfer table. The new contrast trades away node-level signal.

### Chronology and few-shot budgets

The frozen experiment gives the model all source labels and charges the earliest k target records. The comparison fits the same 100-tree learner to the target prefix alone and to the pooled data. Each incident contributes equal positive and total negative weight. Missing target roots consume a budget slot and cannot supply a supervised contrast. An empty training set falls back to the operational ranking. Strictly held-out target records remain in the denominator. The following numbers use the historical invariant representation.

| Charged records | Telecom pooled | Telecom target only | Banking pooled | Banking target only |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 18/51 | 25/51 | 60/136 | 26/136 |
| 1 | 17/50 | 6/50 | 69/135 | 73/135 |
| 5 | 24/46 | 17/46 | 76/131 | 69/131 |
| 10 | 24/41 | 20/41 | 81/126 | 51/126 |
| 20 | 17/31 | 17/31 | 73/116 | 71/116 |
| 50 | 1/1 | 1/1 | 55/86 | 59/86 |

The all-source table measures retrospective transfer. All Banking observations follow Telecom in calendar time. The separate `strict_calendar` check allows training only when the entire training window ends before the earliest test reference begins. No Banking source example is eligible for prospective Telecom transfer. One target record overlaps at Banking k=10 and Telecom k=50. The strict comparison charges both and purges them from fitting. No test case is removed. Verification delays beyond ten minutes are unknown. `novel_target_root` excludes previously labelled target roots from scoring. This is a root-identity holdout within the same environment. `family_excluded_from_source` removes the evaluated mechanism from source supervision. Few held-out dates and repeated architectures constrain uncertainty estimates. The receipt reports descriptive Wilson intervals and paired 1,500-draw date bootstrap intervals.

## Observability limits

The [trace audit](enterprise_trace_coverage.json) checked 6,369,334 sampled spans across all 11 Telecom dates. An exact component match appeared for 0/12 database, 19/19 pod and 4/20 node incidents. Five spans on each side of onset were available for only 0, 6 and 1 incidents respectively. A missing direct match could reflect sampling or separate naming. The experiment does not guess a dependency or convert an absent trace into a healthy observation. This prevents a matched direct-trace attribution claim for the database panel.

## RCAEval regression

[Genesis XVII](../genesis_xvii/rcaeval_analysis_xvii.json) reported 683/735 with 31 loss and 12 delay misses. The published aggregate lacks individual case predictions. Using 220 ExtraTrees, seed 15, balanced per-incident weights, sorted environment and service order, and excluding training examples sharing either benchmark or architecture, the [replay](enterprise_rcaeval.json) scored 675/735, 723/735 at three, 730/735 at five and 0.95186 MRR. Variations of weighting and minimum leaf size checked on Online Boutique did not reconcile the published figures. No claim is made about recovering specific cases among the historical 43.

For each auxiliary modality we regress its service-level score on metric score within the incident using a nonnegative slope. Only positive residuals add support. The joint rule adds the larger residual once, and a missing channel has no effect. Logs alone added to metrics scored 674/735 and traces added to metrics scored 676/735. The joint rule scored 675/735, recovering three and losing three. It recovered two delay errors and one loss error, while regressing on one of each and a further non-network case. These are changes among the replay's own 15 delay and 35 loss misses. Residual evidence is an association check. Cached aggregates cannot establish span completeness, causal ordering under clock skew, independent evidence or exact multi-root recovery.

## Route reconstruction

The [synthetic challenge](enterprise_network.json) uses 48 trials each on random ring, mesh, two-tier and tree routes under heavy-tailed positive delay noise. The same 192 underlying trials appear under three visibility conditions. For each candidate path column a and nonnegative observed delay excess y, the fitted fraction of explained energy is (aᵀy)² / ((aᵀa)(yᵀy)). This profiles out a single unknown nonnegative delay magnitude. Missing timings are omitted. Equal route columns remain in the same competing set. The joint score adds a bounded symptom term. The simulator deliberately weakens the root's local nuisance term, so direct symptoms can actively mislead when two columns coincide.

| Visibility | Symptom top one | Route top one | Joint top one | Route set includes truth | Wrong route singletons |
| --- | ---: | ---: | ---: | ---: | ---: |
| Complete | 123 | 171 | 173 | 173 | 18 |
| About 28% of paths retained | 73 | 137 | 128 | 150 | 27 |
| Identical root and rival columns | 20 | 82 | 24 | 174 | 17 |

A top-one tie break on identical routes is arbitrary. In the aliased panel every route-only singleton was wrong. None is a certification. The challenge assumes observed path membership and an additive disturbance. Real Telecom routing and span evidence did not establish those assumptions. These are single-root controls. An ambiguity set represents alternative origins and cannot be scored as simultaneous fault recovery. Import analysis found only the experimental driver and tests consuming the new backend profile. No production dispatch changed.
