# Operation-conditioned observed trace evidence: source-level correction (not field qualification)

## Root of incorrect enterprise attribution

On pinned Genesis IV main 345862b, `extract_observed_trace_features` preserves known-outcome denominators and worst/best-case operation error-rate bounds. The large-mesh engine's `_v2_trace_scores` ignored those bounds and used all captured spans as the denominator for positive leaf/operation errors. Worse, a missing post phase qualified as a localized span collapse, and a pooled exclusive-latency jump could be solely a shift in operation mix. The separate `rank_multimodal_case(require_observed_trace_comparability=True)` did not fix the V2 path. `require_observed_fanout_evidence` guards only one legacy graph heuristic, not those attribution features.

This is also an integration boundary: the primary operational investigator uses registered-producer receipts and `analyze_operational_evidence`, not the research span-table projector. Other consumers of the causal engine include security RCA and replay/evaluation scripts. No new model, raw ingestion or permissions are wired into serving. Neither call-graph direction nor known-status counts establish independent counterfactual root labels. Archive spans can be incomplete and instrument semantics can differ.

## Exact source-only change

In the opt-in `require_observed_trace_comparability=True` mode, the engine consumes the matched operation's observed error-rate lower bound (normal worst case versus incident best supported) only with bounded operation support, consistent phase-level observed counts and measurable errors. It refuses a reached/possibly truncated row budget. Measured per-operation inclusive duration contrasts use paired median samples; a pooled shift from changing operation mix, a missing phase, leaf/error novelty without a matched baseline, bare traffic silence and historical graph-based root adjustments are not scored as evidence. The graph remains in extraction; it does not drive this research-only candidate because topology is not an intervention graph. Explanations label symptoms rather than asserting a causal origin. Prior confidence calibrators are refused in the opt-in mode. The historical extractor's fields and default/v4/v5/v6 ranking policies are unchanged. The new extraction receipts are additive only for the observed extractor.

References: [SparseRCA: Unsupervised Root Cause Analysis in Sparse Microservice Testing Traces, ISSRE 2024](https://netman.aiops.org/wp-content/uploads/2024/09/SparseRCA__Unsupervised_Root_Cause_Analysis_in_Sparse_Microservice_Testing_Traces__ISSRE24_Camera_Ready_.pdf) motivates operation-local comparisons; missing child observations make even conditional exclusive wall time uncertain. [Retrieval–Reranking Decomposition, NeurIPS 2026](https://arxiv.org/abs/2609.36686) motivates distinguishing retrieval failures from misranking; no oracle injection information or protected labels was used. Repositories and standards already cited in the earlier enterprise protocol and correction informed the review. No external code copied.

## Actual falsification on exact paired controls

These are constructed source-semantics counterexamples with the same raw inputs across methods and no benchmark claims. An observed span score is an ordinal heuristic, not a probability.

| Controlled records | Historical V2 trace score / answered | Opt-in observed mode score / answered |
|---|---:|---:|
| 20 wholly unknown normal + 20 observed errors, one operation (40) | 9.5583 / yes | 0 / no |
| 25 normal, no captured post spans (25) | 6.6413 / yes | 0 / no |
| Fast/slow request composition reverses, both operations unchanged (200) | 8.8949 / yes | 0 / no |
| Genuine 10x slower operation, while 95 fast spans dominate each side (210) | 6.3700 / yes | 6.3700 / yes |
| 10 unknown + 10 known nonerrors in reference; all 20 post known errors (40) | 9.5583 / yes | 7.2450 / yes |

8/8 new unittest controls passed. Direct execution of 7 existing unparameterized Omega IX cases and 10 existing unittest missing-observation cases also passed. A deterministic 30-case source-parity probe across both observed and historical extraction and four frozen factories produced 240 decisions at both exact source revisions; byte-serialized results have the identical SHA-256 81df1c64bfb1f4c64d8bfe9c7f92615b409dfb9518ae9cb80e5f98675c48593f. This is a compatibility control, NOT a replay of the 116/125 public accuracy benchmark. Full pytest/CI, native runtime and global coverage require separate qualification. No held or previously exposed benchmark observations/labels entered this experiment. Candidate remains opt-in, not promoted.

Remaining: sparse or unobserved operations may require abstention; within-operation request context, missing children, sampling changes, operation names across deployments, observation completeness, resource ownership and true causal direction remain unknown. Inclusive latency is not local processing time. No matched field accuracy proof, no new enterprise cohort score, no effect authority. The new W1 OPS-Lite experimental projector stays byte frozen and separate from this source change.

## Metadata-only next-source triage (not admitted)

* [Cloud-OpsBench 2026](https://huggingface.co/datasets/LLM4Ops/Cloud-OpsBench), [paper](https://arxiv.org/abs/2603.00468): publisher states an MIT license is included; deterministic archived Kubernetes snapshots include saved tool responses, log/alert data and available metrics. Case index contains answer-bearing root cause, namespace, taxonomy and queries. Do not pass that index, tools' conclusions or golden trajectories to inference. Custodian must verify data rights, raw temporal/trace schemas, matched phase windows, exposure disjointness and independent labels. Static snapshots may lack traces or comparable chronology; not admitted to the frozen W1 projector.
* [LO2v2](https://zenodo.org/records/18937117), [2026 descriptor](https://oulurepo.oulu.fi/items/4e4c5063-9e1d-49e8-b6b3-294faed77358): CC BY4, OAuth microservice monitoring, 115 independent runs, 640 GB. Labels distinguish expected API test behavior, not verified independent service-root intervention; not an immediate replacement.
* [AgenticOpsEval 2026](https://arxiv.org/abs/2606.29193): its published RCA100 and AIOps2025 licenses are noncommercial and RCA100 has a direct answer-key exposure in searchable public metadata. Not admitted under the conservative rights/exposure policy. Existing Genesis II Aegis/RCABench, RootMosaic, TraceRCA and LEMMA-RCA rejection ledger still applies.

No outside execution, source-data download, label join, external actions or production acceptance followed this source review.
