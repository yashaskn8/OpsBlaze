# TITAN OMEGA XVI | OpsBlaze local qualification

**PARTIAL.** OpsBlaze executed local investigations without an AI provider SDK, paid credentials, a coding plugin or an MCP connection. The full release decision remains **blocked**. Nine Windows test cases remain unresolved, the forecast candidate fails the uncertainty and cost goals, and full defensive scanning and independent acceptance remain open.

`promotion_eligible=false`

`real_world_effect_authorized=false`

| Revision | Git identity |
|---|---|
| Initial clean local main | `757900dbf4c6c4ab808cdf2a596dd2321f047117` |
| Remote main and fast-forward baseline | `d495903abce4c16ec011379030d28fe09cae54b5` |
| Implementation | `1c4c312a0f0ee24007de529858528c9493df630f` |
| Implementation tree | `60b0c43e086f64c6d624bce97208bf777582cbef` |

The evidence commit adds only this directory. The same implementer performed the review. Zero development subagents participated. All controlled effects used simulators. No production calls, external acceptance, changes to G1–G6 or continuous CI monitoring were part of this run.

## What changed

### W1 and W2 · Scope of independence

Detailed personal tooling inventories withheld for privacy.

The only mandatory project command tied to the analyzed assistants was the CodeGraph Python cycle check. The replacement combines a bounded static import graph with the review procedure from Ponytail. Run the graph before a change, trace affected imports to real callers, reproduce the failure, reuse existing helpers and review the changed contracts. This leaves judgment with the reviewer. It introduces no runtime service, daemon or project index.

CodeGraph 1.6.4 reported no cycles on the baseline. Parsing nested imports revealed two static cycles, confirmed in source. The effects gateway now imports its guard at the definition. Evaluation code shares one canonical digest. The old cycles did not imply startup crashes. Across the final four source roots, 762 Python modules and 2,249 edges have zero detected cycles. Missing modules outside those roots, implicit package execution, dynamic registration and symbol-level calls require separate review. [Differential evidence](TITAN_OMEGA_XVI_DIFFERENTIAL_QUALIFICATION.json) documents the disagreement and the limits of equivalence.

Redundant project-level tooling integrations were retired. Runtime independence evidence remains available.

### W3 · Quality and architecture

| Measure | Baseline | Implementation | Scope |
|---|---:|---:|---|
| Ruff diagnostics, full selection | 822 | 820 | Outstanding findings remain |
| Extra identical function bodies | 0.839% | 0.782% | AST proxy, bodies of at least six lines |
| Function size, 99th percentile | 226 | 223 | Lines, maximum still 874 |
| Branch count proxy, 99th percentile | 54 | 54 | Maximum still 281 |
| Python functions | 4,985 | 5,009 | Includes test additions |

The selected Ruff correctness rules reported zero findings. All six Python boundaries passed. The frontend dependency check covered 37 modules and 85 dependencies with zero violations. The longest routines and remaining duplicate logic warrant further work. There is no measurement of total dead code or formal cognitive complexity. See the [baseline](TITAN_OMEGA_XVI_CODE_QUALITY_BASELINE.json), [final metrics](TITAN_OMEGA_XVI_CODE_QUALITY_FINAL.json) and [architecture review](TITAN_OMEGA_XVI_ARCHITECTURE_REVIEW.json).

### W4 · Intelligence and numerical results

All 19 analytical roles retain their responsibilities. They share checks for finite duration and unique evidence references. The isolated simulator executor is role 19. It now rejects invalid operation keys and Boolean counters before consuming authority. Role 20 verifies outcomes separately. Four topology consumers share validation of the graph and tenant binding. Repeated evidence no longer adds corroboration, conflicting observations are rejected, and repeated file-integrity events alone cannot establish a ransomware indicator. [Role evidence](TITAN_OMEGA_XVI_AGENT_HARDENING.json) distinguishes abstentions, observations and unavailable field validation.

The [offline replay](TITAN_OMEGA_XVI_OFFLINE_QUALIFICATION.json) returned HTTP 200 and ran 182 investigations across the reference and candidate paths. The in-process Python audit hook observed zero nonlocal socket connections. It cannot establish host-wide network isolation. Supplied observations have no guarantee of current advisory coverage. Mode B covered local PostgreSQL and Temporal. No external infrastructure or subscription was exercised.

The eight-case synthetic harness previously credited fresh evidence in scoring without supplying freshness to the pipeline. Correcting dispatch moved full F1 from 0.5714 to 1.0 against Core-12 at 0.75. This measures a fixture correction. In the separate 14-case comparison, isolated scored 4/14, Core-12 13/14 and extended/full 14/14. Independent review answered ten correctly and left four unknown. Strict full review answered eight correctly and abstained six times. Results did not surpass XV. Arm runs share inputs and do not represent 182 independent cases. [Collective results](TITAN_OMEGA_XVI_COLLECTIVE_INTELLIGENCE.json) retain the denominators.

The forecast optimization reuses a read-only penalty matrix and reduces repeated summation overhead. It preserves the existing solver, feature order and thresholds. The previously evaluated [UCI traffic](https://archive.ics.uci.edu/dataset/492/metro+interstate+traffic+volume) and [appliances](https://archive.ics.uci.edu/dataset/374/appliances+energy+prediction) data were replayed on Windows with single-threaded BLAS. Both datasets are distributed under CC BY 4.0, attributed to John Hogue and Luis Candanedo respectively. The two archive hashes, projected history and semantic outputs are in [numerical qualification](TITAN_OMEGA_XVI_NUMERICAL_QUALIFICATION.json).

| Metric | Incumbent | Guarded candidate | Interpretation |
|---|---:|---:|---|
| Native MASE | 2.005 | 1.572 | Existing point gain reproduced |
| Traffic MASE | 1.469 | 0.663 | Existing point gain reproduced |
| Native interval coverage | 0.8917 | 0.8733 | Lower |
| Native Winkler score | 15.085 | 16.083 | Worse |
| CPU seconds, 435 calls per arm in revised run | 3.250 | 15.859 | Candidate still costs 4.88 times as much |

Candidate CPU fell from 18.469 to 15.859 seconds across the same-host baseline and revised replays, a 14.13% reduction. The historical 9.32 ratio came from a separate run. Semantic hashes agree across XV and both local runs. The 1,305 scenario slots reuse targets. These results do not provide a fresh holdout. Ten synthetic learning fits took 0.359 instead of 0.719 CPU seconds with equal output hashes and higher peak Python allocation. The [profiles](TITAN_OMEGA_XVI_PERFORMANCE_COMPARISON.json) are descriptive, with no claim of portable speedups. **Candidate rejected for promotion.**

### W5 · Reliability, learning and defensive controls

The opt-in test fixture starts a disposable loopback PostgreSQL cluster, migrates one empty template and clones a database per case. Separate roles and cleanup prevent cases from accumulating active incidents. Capacity and deadlines are unchanged. PostgreSQL 16.16, Temporal CLI 1.10.1, server 1.32.2 and Python SDK 1.38.0 ran locally. Migration checks covered 64 revisions and one head. E5, replay, cancellation and recovery ran in the [native partition](TITAN_OMEGA_XVI_NATIVE_RELIABILITY.json). Durable retry used nine SQL statements and zero repeated provider probes, matching XV. One earlier focused run omitted the disposable opt-in and attempted default local PostgreSQL access. Authentication failed before a successful session. The counted native run used the isolated cluster.

Training snapshots include feature values, schema, tenant, split and reviewer identity. A trusted adjudicator key distinct from both release keys must verify the split. The comparison computes an always-positive validation F1 floor from actual labels. A caller can raise the minimum. The comparison is signed and cannot change authorization. The floor does not measure superiority against a deployed model. Trust in the pinned keys, labels and source observations remains external.

The [baseline](TITAN_OMEGA_XVI_SECURITY_BASELINE.json), [corrections](TITAN_OMEGA_XVI_SECURITY_REMEDIATION.json) and [repeat controls](TITAN_OMEGA_XVI_SECURITY_RESCAN.json) cover known behavioral failures, policy checks and identity of four dependency locks. No full vulnerability discovery, exploitation, advisory audit, Bandit assessment or equivalent scanner rescan was performed. The critical-defect count is unknown. No unauthorized real-world effect was authorized. Local tenant checks passed within the exercised cases. Broader isolation and all operation bounds remain unproven.

### W6 · Regression evidence

| Partition | Passed | Failed | Skipped | Primary cases |
|---|---:|---:|---:|---:|
| PostgreSQL and Temporal | 80 | 0 | 0 | 80 |
| Other Python | 2,776 | 2 | 7 | 2,785 |
| Total | 2,856 | 2 | 7 | 2,865 |

The [regression record](TITAN_OMEGA_XVI_CUMULATIVE_REGRESSION.json) keeps the source revisions and JUnit and case-set fingerprints. The first native run spanned commit creation. A subsequent run on the committed source is recorded separately. Neither repeat runs nor 19 subtests increase the primary denominator. The previous 2,605-case and 2,832-case populations remain separate. The original XV ledger with 682 requirements and 84 context rows is unchanged. The [XVI ledger](TITAN_OMEGA_XVI_REQUIREMENT_LEDGER.json) preserves 944 nonblank source lines plus two instructions. Follow each execution record to the workstream, commands, results and limits. Shared evidence does not imply a separate test per line or a completion percentage.

Two Windows cases failed while attempting to create symlinks with error 1314. They cover archive containment and release chronology. Seven POSIX file-handling cases skipped. The [limitations list](TITAN_OMEGA_XVI_UNRESOLVED_LIMITATIONS.json) names every case. WSL listed Ubuntu but startup failed with `HCS_E_SERVICE_NOT_AVAILABLE`. Neither OS policy nor test assertions were changed. A native Linux run is still required. The earlier run with 13 failures overlapped edits and has no credit toward this result.

[Focused coverage](TITAN_OMEGA_XVI_TEST_QUALITY.json) covered 139 selected tests only. Whole-suite coverage and mutation quality remain open. All 72 Node tests, the TypeScript and Vite build and the packaged Chromium checks passed after selecting an existing isolated Chromium installation. The check covers 12 workspaces, responsive sizes and scroll behavior. Manual assistive technology review remains open.

## Accountability

| # | Question | Answer and boundary |
|---:|---|---|
| 1 | Plugins | Personal inventory withheld. |
| 2 | MCP | Personal inventory withheld. |
| 3 | Essential contributions | Native dependency analysis and engineering review. No mandatory assistant runtime dependency identified. |
| 4 | Existing native capabilities | Evidence graph, local reasoning, forecasting, signed evidence, simulation, recovery, test aggregation and architecture checks. |
| 5 | Newly implemented | Python import cycles and reverse impact, disposable database isolation, stronger evidence and learning contracts, reproducible instrumentation. |
| 6 | Maintained libraries | Python AST and graphlib cover static cycles. Existing import-linter, dependency-cruiser, NumPy and test libraries retained. No new runtime framework. |
| 7 | Removals | Redundant project integrations retired. |
| 8 | Optional | Shared developer tools, AI advisory, external data providers and integration profiles. |
| 9 | Replacement gaps | Full symbol graph, live remote information, identity, editor functions and independent authorization. No full plugin parity claim. |
| 10 | Without coding plugins | Yes for tested local paths. pytest-asyncio is a test dependency. |
| 11 | Without MCP | Yes for tested local paths. No connected server is required by the tested application. |
| 12 | Without LLM credentials | Yes in local-only mode. |
| 13 | All 20 responsibilities | Yes, retained. Per-role field validation is partial. |
| 14 | Better collective reasoning | Inconclusive. The eight-case correction does not demonstrate broader gains. |
| 15 | Better anomaly detection | Partial. Corrected duplicate and corroboration behavior. No new general detection gain. |
| 16 | Better causality | Inconclusive. Topology validation improved. External RCA accuracy is unresolved. |
| 17 | Better forecast | Existing point gains retained. No interval recovery. Candidate rejected. |
| 18 | Lower compute cost | Yes in measured paths. Aggregate production overhead remains unknown. |
| 19 | Better database efficiency | No measured gain over XV. |
| 20 | Native reliability | Local partition passed. Multi-host reliability and external readiness remain open. |
| 21 | Reduced complexity | Partial. Smaller tail function length, unchanged branching proxy. |
| 22 | Less redundancy | Yes for digest, graph validation and repeated numerical work. Duplicates remain. |
| 23 | Better tests | Yes locally, including failure cases and isolation. 33 more primary cases than XV. |
| 24 | Defensive corrections | Partial. Known control regressions were corrected and retested. |
| 25 | Equivalent full rescan | No. Full scanner assessment remains outstanding. |
| 26 | Cumulative qualification | No. All primary cases were accounted for, nine remain unresolved. |
| 27 | Remaining weaknesses | Platform cases, full assurance, numerical cost and intervals, role evidence gaps, current data, long methods and unverified field behavior. |
| 28 | Independent acceptance | G1–G6, production identity and trust pins, protected evaluation, real adapter, multi-host recovery, operator and release-owner approval. |
| 29 | Development subagents | Zero. |
| 30 | Mandatory AI tooling | None for demonstrated local execution. PostgreSQL and Temporal remain service dependencies for durable workflows. |

## Reproduction

Use the implementation commit plus these evidence files. Work from the repository root in an isolated CPython 3.12.10 environment. The [69 installed versions](qualification-windows.txt) describe a Windows replay environment and do not replace the signed or hashed release inputs. Use a clean shell without provider, host, application, PG or PYTHONPATH settings or a repository .env. Put the local PostgreSQL 16 binaries and Temporal CLI on PATH. Use a fresh output directory for each replay.

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:PYTHONUTF8 = '1'
python scripts/check_python_imports.py --impact backend.verified_learning
python -I docs/engineering/omega_xvi/offline.py .venv/xvi/replay
$env:OPSBLAZE_TEST_ISOLATED_PG = '1'
$env:OPSBLAZE_TEST_TEMPORAL_CLI = (Get-Command temporal.exe).Source
python -m pytest -p pytest_asyncio.plugin -o addopts= -m 'integration or pg_e2e' -q --tb=short --junitxml=.venv/xvi/replay/native.xml
Remove-Item Env:OPSBLAZE_TEST_ISOLATED_PG,Env:OPSBLAZE_TEST_TEMPORAL_CLI
python -m pytest -p pytest_asyncio.plugin -o addopts= -m 'not integration and not pg_e2e' -q --tb=short --junitxml=.venv/xvi/replay/other.xml
$env:PYTHONPATH = $PWD.Path
python docs/engineering/omega_xvi/measure.py replay .venv/xvi/replay
Remove-Item Env:PYTHONPATH
```

Use the repository frontend lock and installed Playwright Chromium. Set `PLAYWRIGHT_BROWSERS_PATH` to the local browser directory and `OPSBLAZE_TEST_PYTHON` to the isolated interpreter. Run the following checks after installing the locked frontend dependencies.

```powershell
node --experimental-strip-types --test frontend/tests/*.test.mjs
npm --prefix frontend run build
frontend/node_modules/.bin/depcruise.cmd --config frontend/.dependency-cruiser.cjs frontend/src
node frontend/tests/packaged-accessibility.mjs
```

For the numerical replay, place the two original UCI archives in the replay folder as `traffic.zip` and `appliances.zip`. Compare their hashes to the numerical record. Run each revision with a separate output path. The projection generates history and truth separately. Only the scorer receives truth.

```powershell
$run = '.venv/xvi/replay'
python scripts/project_uci_dual_forecast.py $run held "$run/held"
python -m scripts.qualify_omega_xv_dual_forecast_guard --history "$run/held/held_history.jsonl" --sha256 1faffe1bbc778a379b78c9b59c1b33916f7c49941fe2f87262c9f526e9fa4cf4 --split held --output "$run/predictions.jsonl"
$pin = (Get-FileHash -Algorithm SHA256 "$run/predictions.jsonl").Hash.ToLowerInvariant()
python -m scripts.score_uci_dual_forecasts "$run/held/held_history.jsonl" "$run/predictions.jsonl" "$run/held/held_truth.jsonl" $pin
```

## Engineering references and choice of methods

Licenses below concern the named software or datasets. No plugin source was copied. The [license review](TITAN_OMEGA_XVI_LICENSE_REVIEW.json) retains unknowns where metadata was unavailable.

| Reference and terms | Choice, alternative and measured limits |
|---|---|
| [Python AST](https://docs.python.org/3.12/library/ast.html) and [graphlib](https://docs.python.org/3.12/library/graphlib.html), PSF | Parse without executing modules and check a finite graph. A persistent index would add lifecycle work. Two additional cycles surfaced, with dynamic imports outside scope. |
| [cProfile](https://docs.python.org/3.12/library/profile.html) and [tracemalloc](https://docs.python.org/3.12/library/tracemalloc.html), PSF | Profile self time and allocations alongside elapsed time. Native array memory requires separate measurement. |
| [PostgreSQL templates](https://www.postgresql.org/docs/16/sql-createdatabase.html), PostgreSQL License, [Temporal test environment](https://python.temporal.io/temporalio.testing.WorkflowEnvironment.html), MIT SDK, and [history semantics](https://docs.temporal.io/encyclopedia/event-history) | Clone empty migrated state and use a local service for replay. This addresses shared fixtures while retaining real timing, capacity and recovery checks. Single-host results only. |
| [NumPy solve](https://numpy.org/doc/stable/reference/generated/numpy.linalg.solve.html), BSD-3-Clause, [time-ordered testing](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html) and [calibration](https://scikit-learn.org/stable/modules/calibration.html), BSD-3-Clause | Preserve the time split and linear solver. Reuse invariant work without changing point predictions. A more invasive incremental solver would require separate numerical qualification. The interval defect remains. |
| [Dependent evidence](https://ieeexplore.ieee.org/document/10479547/), research reference, and [Ed25519 verification](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/), Apache-2.0 or BSD | Count each observation once, require independent corroboration and verify the adjudication statement. No probabilistic fusion algorithm was imported. Repeated events and mismatched inputs are tested. Trust anchors still come from outside the model. |
| [NIST SSDF](https://csrc.nist.gov/pubs/sp/800/218/final) and [PyPA dependency specification](https://packaging.python.org/en/latest/specifications/dependency-specifiers/), guidance | Preserve pins, compare lock identities and repeat known controls. Unchanged locks cannot settle vulnerability status. |
| [Property testing](https://hypothesis.readthedocs.io/en/latest/), MPL-2.0 library, and [regression selection](https://digitalcommons.unl.edu/csearticles/11/), research reference | Explicit boundary cases provide deterministic diagnostics. Import impact guides review. Both disjoint partitions ran to avoid relying on selection alone. No comprehensive mutation or property score was inferred. |

See the [manifest](TITAN_OMEGA_XVI_EVIDENCE_MANIFEST.json) for byte-level checks. The manifest establishes consistency of the recorded files. It confers no authority or independent signature.
