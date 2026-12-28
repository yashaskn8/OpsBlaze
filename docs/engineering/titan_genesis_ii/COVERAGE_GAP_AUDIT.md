# Coverage recovery objective — exact Linux baseline and risk-prioritized work

User target updated to **98%+ meaningful coverage**, with substantial independently measured accuracy improvements. The current exact full primary source remains `377f7b8edb902329054ad6d291a3fc70b5e2a6ce`, not the later moving research/product successor. The combined four parent-process coverage artifact reports 249 backend modules, 29,326/32,656 statements (89.8028%), 9,845/12,016 branches (81.9324%), and 87.6858% combined coverage. 3,330 statements and 2,171 branch arcs are not yet covered. At this unchanged denominator, at least 2,677 additional statements and 1,931 additional branches must execute to reach 98% individually; new code may change denominators. This arithmetic is a target gap, not a promise.

The exact original full-run evidence is 3,013 passed, four ambient-proxy constructor failures, three Windows-only skips. Two original Genesis I failures passed in the successor. The collector failure happened before a request, skipping relevant code; the new explicit direct transport and test routing correction independently pass their affected controls, but a new cumulative run is required to count that coverage. Coverage was measured only across the four designated parent processes; separate isolated native-wheel/subprocess work was not silently folded in. Windows path tests cannot be claimed from Linux; `backend/adapters/windows_traces.py` had 0 executed lines (63 statements/20 branches), and `backend/workflows/agentic_activities.py` similarly had no measured execution (35 statements/4 branches); determine genuine runtime instrumentation and platform-specific scope, not platform omissions as a reason to suppress files.

## Largest measured gaps

| Module | Missing statements | Missing branches |
|---|---:|---:|
| live_collector.py | 501 |181|
| evaluation/causal_rca_engine.py |89|63|
| investigator/runtime_causal.py |88|58|
| probes/operational_gateway.py |80|60|
| api.py |101|32|
| security_connectors.py |59|51|
| security_infra_data.py |54|56|
| routers/security.py |78|29|
| evaluation/enriched_rca_features.py |44|55|
| evaluation/rcaeval_blind.py |50|42|
| investigator/causal_engine.py |38|47|
| adapters/windows_traces.py |63|20|
| evaluation/multimodal_rca.py |49|33|
| omega_xii_security_and_stats.py |53|26|
| security_ingest.py |45|28|
| vulnerability_intelligence.py |36|36|
| security_analytics.py |43|23|
| security_app_finance.py |32|31|
| collaborative_intelligence.py |32|30|
| effects/gateway.py |48|10|

The leading 20 modules contain 1,569 missing statements (47.1% of all missing statements) and 925 missing branches (42.6% of all missing branches). Covering even all these gaps alone would still miss 98%. Largest gap is live collector, with 501 statements and 181 branch arcs unexecuted, 28.5% combined coverage. This identifies targets, not proof of defects. Prioritize **behavioral and authorization invariants**, valid and invalid input contracts, cancellation/recovery, actual collector failure/malformed observations, provenance, uncertainty and error semantics. Avoid purposeless tests solely hitting lines, suppressions, changing coverage exclusions, narrowing denominators, or weakening real safety conditions. Use dedicated disposable loopback/mock fixtures and research data only.

## Six-worker allocation

W1 causal engines/runtime, root/evidence correctness, real RCA generalization; W2 evaluators, input custody, adapters and independent scoring; W3 collector and streaming anomaly gaps, highest missing statements; W4 security observation/role/graph provenance and authority branches; W5 forecasting/learning and security API scopes; W6 effect authorization, operational gateway, workflow/native failure paths, independent coverage audit and scan→adjudicate→remediate→regression→rescan. Workers first retain and complete any already frozen valuable experiment, then use independent review/test files on the integrated source, report actual differential coverage with matched selectors and source, and provide genuine regression evidence. Coordinator integrates before next complete Linux run. No benchmark-specific tests or fabricated accuracy. Continue until the best feasible honest target or actual blockers are established, not merely the next boundary.

Exact gap matrix includes all 249 repo-relative measured files, each missing line and branch arc from original combined JSON (`COVERAGE_GAP_MATRIX_377F7B8.json.gz`), source coverage JSON hash `1af38999ef3e06a34911598670156c645791789831068bfe7bad3a835c335d3a`, compressed matrix SHA256 `120b982c67288d3af9642316f5b27401f8bb9e25c964f45d05664435fde11c70`. Use source-aware line mapping when applying gaps to newer revision; do not blindly compare different denominators. No protected labels, credentials, raw dataset or private paths in matrix.
