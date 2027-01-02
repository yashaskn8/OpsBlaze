# Scoped live library workload and trace integration qualification

Historical measured OpsBlaze source: `b318bdfedfb7c280f048b4f7ed6ae81be667d21e` (exported backend directory, no edits).
Installed genuine pandas 3.1.2, scipy 1.18.1, numpy 2.5.5.

## Reproduction

Place these scripts in a directory inside the OpsBlaze repository (or pass --source-root for an exported archive), and use an existing fully qualified Python environment with the libraries above and OpsBlaze dependencies. No third-party repository startup, deployment, purchase or remote targets is required.

```sh
python scripts/local_workload_assurance/run_all.py --output-dir /outside/source/new-evidence-directory
# or explicitly point at a frozen export, whose commit is a reported identity:
python scripts/local_workload_assurance/run_all.py --source-root /path/to/export --reported-archive-commit COMMIT --output-dir /outside/source/new-evidence-directory
```

The first run uses 180 real gateway requests and 360 library results. Subsequent trace runs use 108 serial plus 48 parallel gateway requests and 312 library results. Each result is independently checked against exact pure Python aggregation or known linear-equation solution. All 13 trace phase cases are existing exposed fixture diagnostic cases, **not blind/unseen**. All requests stay on the loopback address. The original measured metrics were offered through a Prometheus-compatible bounded local shim, not native Prometheus or production ingestion. The phase error fraction is not an actual one-hour sample.

## Actual observed results

Collector: 54/54 threshold states, 9/9 measured decisions, 108/108 dashboard value projections in the first run. Fault-affected service groups 9/9. A *hypothetical* treatment of symptom groups as root sites is 5/9. It is not a production OpsBlaze root detector; the legitimate existing triage intentionally makes no causal finding.

On actual fully observed same-clock trace records:
- Native `summarize_spans → score_trace_decomposition → fuse_modalities_adaptive` default trace-only ranking: injected-site top-one 4/8 fault phases, no ranking 4/5 healthy controls.
- Research-only `trace_adapter.qualify`: injected-site top-one 8/8, candidate sets exactly match 13/13 injected-site sets, including 5/5 empty healthy control sets. 14/14 malformed/incomplete/ambiguous controls abstain. Zero causal certificates. Native ranking does not emit exact sets; its exact-set result is therefore not measured. Native comparison uses only the same trace evidence, not the full multimodal OpsBlaze operational stack.

The existing interval union algorithm is reused unchanged. In 4 parallel phases it obtains 4/4 vs direct duration subtraction 3/4; the all-delays phase has exclusive gateway p95 135.28ms versus naive subtraction 0ms. This is an existing capability under actual workload stress, not a newly implemented math engine.

The adapter is intentionally limited to an explicitly supplied validated FixtureTopology (bounded synchronous star with 1–7 direct children), expected request count, synchronous same-clock parent containment, independently interpreted HTTP response propagation contract, and fixed observed p95/error thresholds. It does not accept arbitrary unauthenticated remote sources or infer correctness from a supplied digest. A trusted-local-fixture flag is a scope gate, not cryptographic authentication. Missing metric observations do not invalidate additional complete trace observations; missing trace spans do. Actual overlapping synchronous child calls are permitted only by the approved parallel layout. Unexpected overlap under the serial layout, off-clock/out-of-parent timestamps, duplicated/missing requests or spans, inconsistent status/timing, or unsupported topology abstain.

Do not deploy or expose the adapter as a production RCA endpoint. Improve trace ingestion identity, local source binding, independently authenticated topology and partial-observation limitations before any production promotion. Effect causality and generalization remain unqualified.

## Source release provenance

Read-only shallow source clones were pinned to pandas v3.1.2 (c00460c6f8607524c07f0b506fb232256e1dded2) and SciPy v1.18.1 (e4e854eaa8f18d807cd3496028e257e36caa93cc). The local services used the corresponding installed distributions; the cloned repositories were not executed. The generic portable adapter replayed the preserved actual trace records against a3e688a, with the same results and zero certificates.
