# Runtime role recovery — Omega XIV critical-failure continuation

Scope: internal analytical correctness, read-only inventory applicability and controlled evidence provenance. No real-system incident, deployment, compromise, external validation or response authority is asserted. The prior 322-investigation/120-recommendation matrix was not restarted or silently relabeled as new evidence.

## Exact source and independent measurements

- Incumbent serving source `956fd81d26ff257e5a8879ee01641ae75aa1f101`, tree `8ae2ef6b67f0f53e9a0403f76e1057eb0d27244a`, independently linked by root to the published checkpoint.
- Role 01/07 source `4c808b5591334de9e21d116b76fde20054e44bcb`, tree `510804781a987e0127c5fb52c5281d25dfc6a84b`: bounded PyPI ordered intervals, PEP 503 names, PEP 440 release ordering, direct temporal cutoff, exact inputs, deduplicated threat hypotheses and supply-chain churn, stable content-bound refs and independent re-derivation of applicability. Unknown local builds are not a negative finding. No authorization policy change.
- W6 independently preregistered and adjudicated actual reviewed publisher metadata against selected historical published PyPI release uploads (not simulated installed versions). All 238 distinct advisory/release pairs: 31 affected, 207 unaffected, each actual runtime role 31 TP/207 TN/0 FP/0 FN/0 abstentions. The incumbent's exact-list-only schema could not represent these ranges: 238 abstentions. **There are no common answered pairs; this is representational coverage recovery, not a measured paired accuracy improvement.** The two owned lock snapshots contain one unique matching advisory/package/version, unaffected; no owned positive evidence. Independent W6 receipt `33ba68c`, `docs/engineering/OMEGA_XV_ROLE_ADVISORY_APPLICABILITY.json`, SHA256 `2af4e13fcf5e194b734c1b7c85e8712b6edf6259a01d6de2bc7be22fd4a6a123`.
- Independent W5 review exposed malformed PyPI name/version fast paths; `8de5ae8d346f10dabfa15454cb14f8d92517a1c9`, tree `09a702d2d5db75537b78797e2e0ddc8c885f6d86` (sibling source commit from 4c808b5, not part of the e57ebce tree) rejects invalid publisher identities and explicit versions, leaves malformed observed versions unknown and valid explicit local releases applicable, refuses bad digest pins, and stops a quadratic vulnerability join above 4,096 possible pairs without pretending safety. W6 independently replayed both original pinned input manifests without reopening labels: byte-identical candidate outputs, owned SHA256 `deab8f6dfb334bdd76c67090bc5f656b329d89f4747428efb92822c20bd535fd` (2 rows), public history SHA256 `bc6c35a28a0d97a84e3894a5fe8a8e2e18443b1d0de909d413a0caec2fd3e099` (238 rows). No further held tuning.
- Compatibility review caught a regression from 4c808b5's added typed advisory publication-time validator: the incumbent cutoff contract intentionally admits unzoned typed records to a quarantine receipt rather than throwing during construction. Source `178e4d2e18b15e8b9147ee4bc7f422af72750720`, tree `da643c2b9ac6c98f12ab6d3077b1852d6f454dbf` restores that constructor behavior while direct applicability returns unknown on invalid publication time, and direct/as-of readers suppress matches. The original cutoff tests plus direct contract pass 7/7; final integrated prediction recheck was requested (guard-only 8de byte equality already independently verified).
- W5 separately verified both pinned artifact hashes for packaging 26.4 against official PyPI, zero transitive dependencies, 55 runtime / 57 titan-linux pins audited, zero skipped / known advisories at that source. The version package was already pinned by the build lock, but now is explicitly a runtime dependency.

## Primary-evidence, correlation and independent verification recovery

Source `e57ebcebab1317884e64e79ab13393faabd716d4`, tree `c53104a8f102bc63d163fac925221c52d334cec4`. The existing graph trusted agent-authored reference strings as primary nodes, counted distinct alias strings rather than exact records, formed graph-only incidents even without admitted current-window evidence, and could accept a true citation belonging to a wrong asset. A bare Boolean could even reach an independently-confirmed label on a direct graph object. The corrected primary roster is read-only, built once from the same admitted records read by agents, rejects ambiguous serializations, and distinguishes asset-owned observations from global advisory context. The production default graph cannot grant independently-confirmed status from a Boolean. The preexisting seven-state control remains explicitly simulator-only.

Actual same authored provenance control on incumbent and e57ebce:

| Contract observation | Incumbent | Corrected |
|---|---:|---:|
| Invented primary citation nodes | 2 | 0 |
| Claimed unique observations | 2 | 0 |
| Outcome from unauthenticated Boolean | independently_confirmed_incident | insufficient_evidence |
| Inferred graph-only incident groups | 1 | 0 |
| True citation on wrong asset rejected | no | yes |
| Effect-authorized | false | false |

See `provenance-control.json`. This is controlled regression evidence, not classification or incident accuracy.

## Focused qualification

All runs used a single pinned logical CPU (3) and the preexisting qualified Python environment, no privileged effects. No prior completed matrix was replayed.

| Source / population | Result |
|---|---|
| 4c808b5, original exposure provenance and supply-chain suite + 18 new bounded role controls | 33/33, 16.06 s |
| Initial pre-fix graph change, defined 76-case population | 58 passed / 18 failed, 66.46 s; all 18 exposed optional service-account roster `None` iteration TypeError. Not published. |
| e57ebce, exact same population after optional stream repair, including seven new provenance/correlation/verifier controls | 76/76, 19.69 s |
| 8de5ae8, same 33 role controls + seven identity and cardinality controls | 40/40, 46.67 s |
| 178e4d2, original cutoff controls and direct unzoned advisory contract | 7/7, 0.76 s |
| Combined W3 graph+identity+cutoff, c893d3e224f30b894eedb73aae310c3fc08d8519 / tree b84b7bcb57b769bf87ff6c3b35252c95c6d0290b, small affected architecture/HTTP/temporal suite | 12/12, 66.61 s |

Exact pytest file arguments (all runs also with `--override-ini addopts='' -p no:cacheprovider` and `PYTHONHASHSEED=0`):

- 33: `tests/test_runtime_advisory_applicability.py tests/test_omega_xiii_exposure_provenance.py tests/test_agentic_defense_and_supply_chain.py`
- 76: `tests/test_runtime_graph_bound_evidence.py tests/test_runtime_evidence_contributions.py tests/test_omega_xiii_agent_boundaries.py tests/test_runtime_advisory_applicability.py tests/test_omega_xiii_exposure_provenance.py tests/test_titan_omega_x_redteam.py::test_evidence_graph_revisions_and_reopening`
- 40: `tests/test_runtime_advisory_identity_bounds.py tests/test_runtime_advisory_applicability.py tests/test_omega_xiii_exposure_provenance.py tests/test_agentic_defense_and_supply_chain.py`
- 7: `tests/test_omega_xiii_temporal_admission.py tests/test_runtime_advisory_identity_bounds.py::test_unzoned_typed_advisory_may_be_counted_but_never_supports_direct_applicability`
- 12: preceding 7 plus `tests/test_titan_omega_x_architecture.py::test_defect_a_b_g_h_real_execution_accounting_threat_intel_freshness_and_policy tests/test_titan_omega_x_architecture.py::test_defect_d_failure_isolation_and_defect_e_authenticated_handoffs tests/test_titan_omega_x_architecture.py::test_defect_f_independent_verification_rejects_fabricated_citations tests/test_titan_omega_x_architecture.py::test_defect_i_windowed_streaming_and_backpressure_and_repolens_optional_interface tests/test_titan_omega_x_architecture.py::test_omega_x_http_routes_auth_and_end_to_end`

The 33, 76, 40, 7, and 12 populations overlap; they must not be summed as unique tests. Complete integrated-source assessment remains the independent W6 responsibility.

## Exact remaining limits

- The expanded public range replay measures only applicability of valid published releases to public advisory intervals. No external field detections, compromise confirmations, real installations, or validated recovery.
- The role source supports bounded PyPI intervals only. Other ecosystems still use literal explicit affected-version records; unsupported/withdrawn or unavailable publisher records remain outside measured coverage. Local modified builds may be unknown. No extrapolation from advisory exposure to execution.
- The legacy standalone vulnerability evaluator is a different code path; its historical generic comparator and OSV parser still need a separately qualified correction (particularly compound PEP 440 versions and unsupported OSV limit events). The new role path does not silently invoke that legacy comparator.
- An admitted evidence roster is not an authenticated external publisher, deployment map, or independent human confirmation. Source bindings prevent identity/subject spoofing, not all semantic errors.
- The financial legacy `txn-service` subject is not a learned real deployment identity. Current-window grouping reduces mistaken cross-domain association but does not prove causal relationships; Agent 08 may appropriately abstain on absent topology.
- No claim of new comprehensive 19+1 field accuracy; the prior component matrix remains the historic coverage/fault-control record. Representative external data for most roles and independent actual owner validation remain unestablished. Extremely large graph relationships still require further profiling and rate bounds beyond the new bounded advisory join.
