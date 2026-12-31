# OpsBlaze — Genesis VIII Qualification Report

- **Base commit (Genesis VII):** `44688ac946e2e15577618b8551d5e84d0c9a2277`
- **Genesis VI commit:** `ee477e601eeca438432c5ef4255419a8848e921f`
- **Frozen candidate `causal_engine.py` SHA-256:** `2ca54f0cf440f11875cf358f769ce8d2882d699d71dd2713fb299df4beb0bd32`
- **Execution mode:** Windows 11 native only (Python 3.12.10), single primary agent (no subagents, no parallel agents, no delegation).
- **Procedural isolation disclosure:** Commitments, generators, and scoring rules were frozen in [design.json](design.json) before modifying backend algorithms. Single-agent procedural isolation is **not** equivalent to an externally controlled independent evaluation. All scored splits are now classified `EXPOSED_REGRESSION_ONLY`.
- **Execution & promotion boundary:** Zero automatic execution (`auto_execute=False` everywhere), zero automatic policy promotion (`promotion_eligible=False`), zero external AI/MCP dependencies. Simulated banking/telecom panels are strictly separated from real public historical measurements and are **not** production enterprise qualification.

---

## 1. Repository Audit & Capability-to-Implementation-to-Evidence Matrix

| Capability | Pre-Genesis VIII State | Gap / Defect Found | Genesis VIII Resolution | Evidence |
| --- | --- | --- | --- | --- |
| **G7 operational causal engine** | `causal_engine.py`, `runtime_causal.py` | Premature stop at `ordinal_score >= 4.5` (generic 500/503 `3.5` + degraded caller boost `1.0` = `4.5` stopped after `[H, D]`); `SYMPTOM` callers skipped unchecked; **`test_genesis7_operational.py::test_unexplained_degraded_caller_can_have_a_second_unhinted_fault` failed on HEAD `44688ac`**. | Fixed stopping predicate in `run_evidence_driven_investigation`, `run_bayesian_investigation`, and `runtime_causal.py`; added `runtime_diagnostics` fallback. | `54/54` Genesis VI/VII/VIII tests pass; `149/149` core suite pass. |
| **G7 grader & missing studies** | `scripts/genesis7_panel.py`, `design.json`, `transfer.json` | 14 defects audited: strawman `fixed` wasted budget on absent probes; 5-probe `all` mixed with 4-probe comparators; abstentions folded into `exact`; missing per-case predictions/CIs/selective accuracy; `transfer.seed`, `mechanism`, and RIPE Atlas `forecast` studies unpublished; seeds not published. | Built [genesis8_eval_protocol.py](../../../scripts/genesis8_eval_protocol.py), [genesis8_forecast_eval.py](../../../scripts/genesis8_forecast_eval.py), [genesis8_mechanism_eval.py](../../../scripts/genesis8_mechanism_eval.py); recovered G7 seeds; published [causal_results.json](causal_results.json), [forecast_results.json](forecast_results.json), [mechanism_results.json](mechanism_results.json). | Bit-exact reproduction of G6 (`54/384`) and G7 (`199/384`) verified. |
| **Adaptive evidence intelligence** | Rule-based `health_witnesses` + reversed `queue.insert(0, ...)` | No posterior uncertainty model, no EIG/VOI prioritization, no modeling of `service_health`'s partial observability of `config_mismatch`, no explaining-away updates. | Implemented `run_bayesian_investigation` (sequential Bayesian VOI + Bernoulli entropy + expected resolved count + sibling-independent fan-in early stop + clean healthy 1-probe stop + soft verified memory priors). | Beats `g7_adaptive`, `g6_adaptive`, `static_pq`, and `hint_rule` on `dev`, `eval_disjoint_v1`, `eval_disjoint_v2` at **20–36% lower probe cost**. |
| **Hidden common-cause reasoning** | 1-hop `UNRESOLVED_SHARED_DEPENDENCY` only | Missed multi-hop unobserved shared dependencies and undeclared latent confounders (simultaneous generic 503s with no shared edge). | Added transitive minimal common downstream dependency discovery (with exact `hops`) + opt-in `LATENT_COMMON_CAUSE` detection emitting competing explanations & minimal discriminating evidence request. | **120/120** (`dev`), **108/108** (`eval_disjoint_v1`), **108/108** (`eval_disjoint_v2`), **0** false certifications across all 3,552 cases. |
| **Multi-root SCM & counterfactuals** | Heuristic scores only | No sparse root-set posterior, counterfactual ablation, or tamper-evident receipt. | Added `compute_causal_posterior` (model-relative sparse root-set ranking + `do(r=healthy)` ablation) and `compute_investigation_receipt` (canonical SHA-256). Completed 1,152-trial continuous SCM `mechanism_v1` benchmark. | Honest finding: simpler `g3_max` won `mechanism_v1` exact (`396/1152`, F1 `0.6719`, `2.20s`), retained over complex beam search (`326/1152`, latent `14/32`). |
| **Predictive intelligence** | Point/interval `forecast_series` only; RIPE Atlas downloaded but unscored | No probabilistic exceedance risk, survival/EVT/Markov/multivariate peer evaluation, or RIPE Atlas qualification published. | Completed full RIPE Atlas 1001 (`40,327+` real test slots, 5/15/30/60m) + 3 real public transfer datasets (`traffic`, `appliances`, `elec_demand`). Added strictly causal `forecast_event_risk` with windowed Page-Hinkley drift detection to `backend/security_forecasting.py`. | See Section 5; real improvements on Brier, PR-AUC, ECE, RMSE, and Winkler score with honest baseline disclosures. |
| **Banking & telecom primitives** | Cosmetic G7 label swaps; security-only `banking_reference_env.py` | Operational causal engine lacked reusable replication, settlement, 2PC, packet-loss, link, routing, and DNS fault primitives. | Added 7 domain-agnostic fault classes, recovery templates, log/metric classifiers, and prompt-injection-hardened `health_witnesses` routing (zero benchmark hardcoding). | `domain_transfer_v1`: `0/256` (G6/G7/`static_pq`) → **`116/256`** (`g8_candidate`), **`224/256`** (`full_info_oracle`). Remaining gap documented in Section 6. |
| **Collective intelligence** | G6 2,000-asset / 4,096-node verified graph | `count_independent_evidence` and `determine_asset_outcome` scanned all `self.nodes.values()`. | Switched both methods to the existing `self._claims[asset]` index (`O(deg(asset))` per call, identical semantics). | G6 fleet replay **100%** preserved (`44/44` small, `32/32` large, `10.28s` vs historical `10.86s`). |
| **Verified learning & evolution** | Fixed 3-arm simulator selection only | No distribution-shift check, failure-driven curriculum, contextual family policy, or rollback artifact digest. | Added `detect_distribution_shift`, `derive_failure_curriculum`, `learn_contextual_policy`, and `evaluate_contextual_policy` (all `promotion_eligible=False`, `auto_deploy=False`). | Tested for tamper rejection, split overlap rejection, unseen-family fallback, and regression rollback. |
| **Enterprise backend engineering** | Clean static posture (0 bare excepts/eval/shell=True) | Needed prompt-injection hardening in health/log parsing and fresh `CONSTRAINTS.md` verification. | Added `_is_injection_text` filter, verified zero regressions across auth matrix, OpenAPI, requirements ledger, migrations, secrets, Ruff, Bandit, import-linter, Python cycles, frontend build, `depcruise`, and 72 Node tests. | See Section 8. |

---

## 2. Genesis VI & Genesis VII Exact Reproduction (Exposed Regression-Only)

Both published `.venv/g7/vi.local` and `.venv/g7/vii.local` matched **bit-for-bit** on `input`, `labels`, and `predictions` SHA-256 digests:
- Recovered `panel.seed`: `3925ade7bd229c39172ee67e6e5dff73` (matches `genesis_vii/design.json` commitment `0322389a...`)
- Recovered `transfer.seed`: `4904ec8c8e2b561f5262722482517a70` (matches `genesis_vii/transfer.json` commitment `2b3ffc2c...`)
- Genesis VI (`ee477e6`) on `panel.seed` (384 pairs): adaptive **`54/384`** (`B=26, T=28`), `missing` unsafe `96/96`.
- Genesis VII (`44688ac`) on `panel.seed` (384 pairs): adaptive **`199/384`** (`B=101, T=98`), `static` **`264/384`** (`B=134, T=130`), `missing` `96/96` safe, `disputed` `96/96` safe.
- Genesis VI (`ee477e6`) on `transfer.seed` (384 pairs): adaptive `119/384` (`B=62, T=57`).
- Genesis VII (`44688ac`) on `transfer.seed` (384 pairs): adaptive `219/384` (`B=116, T=103`), `static` `321/384` (`B=160, T=161`), `hint` `313/384` (`B=159, T=154`).
- Note: The earlier December 29 `32/192` result remains historically reported and unreproduced.

### Grader Defects Identified in `scripts/genesis7_panel.py`
1. `FIXED_RUNBOOK` paid cost for absent probes (`application_logs`, `timeseries_metrics`) while `ADAPTIVE` skipped absent probes (unequal budget handling).
2. 5-probe full-information `all` appeared alongside 4-probe budgeted comparators.
3. Ambiguous abstentions folded into `exact` accuracy; `count_correct` gave credit for `0 == 0` without enforcing `ABSTAIN`.
4. Per-case predictions, Wilson 95% CIs, paired bootstrap CIs, selective accuracy, coverage, latency/memory, and stratum splits (identifiable / ambiguous / insufficient) were absent.
5. `banking` and `telecom` differed only by 2 extra proxy edges and cue dropout (`0.21` vs `0.28`).
6. Seeds were not published after freeze, and the planned `mechanism` and RIPE Atlas `forecast` evaluators were never committed.

---

## 3. Causal & Adaptive Evidence Qualification Results

Full metrics, Wilson 95% CIs, paired bootstrap 95% CIs (4,000 resamples), per-stratum, and per-family breakdowns are in [causal_results.json](causal_results.json). `full_info_oracle` is unbudgeted and listed separately.

| Split | `n` | `g6_adaptive` | `g7_adaptive` | `hint_rule` | `static_pq` (strongest baseline) | **`g8_candidate` (Bayesian VOI)** | `full_info_oracle` (separate) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `dev` | 560 | 254/560 (45.4%), `fc=148`, `cc=40/120` | 368/560 (65.7%), `fc=80`, `cc=80/120` | 472/560 (84.3%), `fc=40`, cost 5.14 | 482/560 (86.1%), `fc=40`, `cc=80/120`, cost 7.00 | **522/560 (93.2%)**, `ident=282/320`, `fc=0`, `cc=120/120`, **cost 4.46** | 520/560 (92.9%), `fc=40`, cost 8.00 |
| `g7_panel` | 864 | 405/864 (multi 54/384), `fc=96` | 664/864 (multi 199/384), `fc=0` | 796/864 (multi 319/384), cost 5.29 | 738/864 (multi 264/384), cost 7.00 | **738/864 (multi 264/384)**, `fc=0`, **cost 5.00** | 864/864 (384/384), cost 8.00 |
| `g7_transfer` | 864 | 468/864 (multi 119/384), `fc=96` | 682/864 (multi 219/384), `fc=0` | 781/864 (multi 308/384), cost 5.18 | 799/864 (multi 321/384), cost 7.00 | **799/864 (multi 321/384)**, `fc=0`, **cost 5.00** | 864/864 (384/384), cost 8.00 |
| **`eval_disjoint_v1`** | 504 | 275/504 (54.6%), `fc=93`, `cc=36/108` | 348/504 (69.0%), `fc=72`, `cc=36/108` | 393/504 (78.0%), `fc=72`, cost 5.31 | 425/504 (84.3%), `fc=36`, `cc=72/108`, cost 7.07 | **461/504 (91.5%)**, `ident=209/252`, `fc=0`, `cc=108/108`, **cost 5.61** | 468/504 (92.9%), `fc=36`, cost 8.00 |
| **`eval_disjoint_v2`** | 504 | 267/504 (53.0%), `fc=91`, `cc=36/108` | 327/504 (64.9%), `fc=72`, `cc=36/108` | 384/504 (76.2%), `fc=72`, cost 5.29 | 426/504 (84.5%), `fc=36`, `cc=72/108`, cost 7.07 | **462/504 (91.7%)**, `ident=210/252`, `fc=0`, `cc=108/108`, **cost 5.63** | 468/504 (92.9%), `fc=36`, cost 8.00 |
| **`domain_transfer_v1`** (synth) | 256 | 0/256 (0.0%) | 0/256 (0.0%) | 128/256 (50.0%, F1 0.7000) | 0/256 (0.0%) | **116/256 (45.3%, F1 0.6516)**, `fc=0`, cost 6.14 | 224/256 (87.5%, F1 0.9524), cost 12.00 |

### Paired Bootstrap 95% CIs (`g8_candidate` minus comparator, safe decision accuracy)
- `dev`: vs `g6` **`+0.4786` `[+0.4375, +0.5196]`** (`+268/-0`), vs `g7` **`+0.2750` `[+0.2393, +0.3125]`** (`+154/-0`), vs `static_pq` **`+0.0714` `[+0.0500, +0.0929]`** (`+40/-0`), vs `hint_rule` **`+0.0893` `[+0.0518, +0.1286]`** (`+87/-37`).
- `eval_disjoint_v1`: vs `g6` **`+0.3690` `[+0.3254, +0.4107]`** (`+188/-2`), vs `g7` **`+0.2242` `[+0.1845, +0.2639]`** (`+117/-4`), vs `static_pq` **`+0.0714` `[+0.0496, +0.0952]`** (`+36/-0`), vs `hint_rule` **`+0.1349` `[+0.0952, +0.1766]`** (`+92/-24`).
- `eval_disjoint_v2`: vs `g6` **`+0.3869` `[+0.3433, +0.4306]`** (`+199/-4`), vs `g7` **`+0.2679` `[+0.2262, +0.3115]`** (`+142/-7`), vs `static_pq` **`+0.0714` `[+0.0496, +0.0952]`** (`+36/-0`), vs `hint_rule` **`+0.1548` `[+0.1091, +0.1984]`** (`+111/-33`).
- `g7_transfer`: vs `g7` **`+0.1354` `[+0.1134, +0.1586]`** (`+117/-0`), vs `static_pq` `0.0000` (`0/0`, **−29% cost**), vs `hint_rule` `+0.0208` `[-0.0058, +0.0475]` (`+75/-57`).
- `g7_panel`: vs `g7` **`+0.0856` `[+0.0671, +0.1042]`** (`+74/-0`), vs `static_pq` `0.0000` (`0/0`, **−29% cost**), vs `hint_rule` **`-0.0671` `[-0.0949, -0.0405]`** (`+45/-103` — because `g7_panel` hardcodes `partial=(DB, CONFIG)` with `CONFIG` unhinted, matching `hint_rule`'s `(C, P, Q)` tie-break).

Peak memory on 84-case slice of `eval_disjoint_v1`: `g8_candidate` `98,966` B vs `g7_adaptive` `73,894` B vs `static_pq` `69,097` B. CPU latency: `1.08–1.54 ms/case` (`eval_disjoint_v1`/`v2`/`g7_panel`/`g7_transfer`).

### Per-Family Failure Classifications (Honest Reporting)
- **Why `g8_candidate` beat `static_pq` on `eval_disjoint_v1`/`v2` and `dev`**: `static_pq` lacked `LATENT_COMMON_CAUSE` detection (`36` false certifications on `v1`/`v2`, `40` on `dev`), whereas `g8_candidate` achieved **0** false certifications and **100%** common-cause ID at **20–36% lower probe cost**.
- **Remaining misses on identifiable `eval_disjoint_v1`/`v2` (`43` and `42` misses, ALL under `max_probes=4` out of 5)**: Information-theoretic budget limit when unhinted faults require the 3rd direct probe (`dual_blind`: `7/36` v1, `15/36` v2; `dual_async`: `27/36` v1, `31/36` v2; `healthy_shared`: `32/36` v1, `29/36` v2; `single_chain`: `35/36` v1, `27/36` v2). `full_info_oracle` hit `252/252` (`100%`) identifiable exact on both splits.
- **Why `domain_transfer_v1` (synthetic) was `116/256` (`g8`) vs `128/256` (`hint_rule`) vs `224/256` (`oracle`)**:
  1. `bank_replication_failure` (`0/32` even for oracle): the frozen generator omitted `[gw, repl]` from `edges` while setting `gw` degraded (`502`), leaving `gw` as a disconnected second root. Documented honestly without altering the frozen split.
  2. `bank_dual_ledger_settle` (`0/32` `g8`) and `tel_dual_dns_loss` (`0/32` `g8`): with 1 unhinted fault in a 7-probe menu and `max_probes=4`, the uniform unhinted prior slightly favored `P`/`Q` (`0.50`) over `L`/`M` (`0.44`).
  3. On single hinted faults (`settlement_delay`, `txn_inconsistency`, `dns_failure`, `packet_loss`, `routing_instability`), `g8_candidate` recovered `116/160` (`72.5%`, matching hint presence rate).

---

## 4. Mechanism-Level Continuous SCM Study (`mechanism_v1`, 1,152 Trials)

Full breakdown in [mechanism_results.json](mechanism_results.json) (6 families × 32 systems × 6 arms = 1,152 trials; completes Genesis VII `design.json`'s unpublished mechanism study).

| Localizer | Exact | Precision | Recall | F1 | False Null | Latent Hits | CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`g3_max` (retained)** | **396/1152 (34.38%)** | **0.5382** | 0.8940 | **0.6719** | **8/192** | 0/32 | **2.20s** |
| `g4_sparse` | 337/1152 (29.25%) | 0.5165 | 0.8383 | 0.6392 | 11/192 | 0/32 | 11.17s |
| `g5_sparse` | 285/1152 (24.74%) | 0.4349 | 0.8390 | 0.5728 | 11/192 | 0/32 | 9.83s |
| `g8_beam` | 326/1152 (28.30%) | 0.4782 | **0.9749** | 0.6416 | 17/192 | **14/32** | 69.03s |

**Scientific conclusion:** Per execution discipline, we **retain** the simpler `g3_max` (`scripts/genesis3_mechanism.py`) as the strongest overall exact/F1/CPU localizer. `g8_beam` uniquely detected `14/32` latent-confounded trials and achieved highest recall (`0.9749`), but at lower precision and `31×` higher CPU cost.

---

## 5. Predictive Intelligence Qualification (Real Public Historical Datasets)

Full tables in [forecast_results.json](forecast_results.json). Zero synthetic data, zero zero-fill for missing slots, strict chronological + environment-disjoint splits.

### Primary: RIPE Atlas Measurement 1001 (32 probes × 2,304 5-min UTC slots; probes 0–7 dev, 8–31 test after 2-day warm-up; loss ≥ 10%)
- **h = 5 min (`n=40,327`, `pos=1,002`):**
  - `persistence`: Brier `0.00917`, ECE `0.00917`, PR-AUC `0.5474`, F1 `0.8154`, FA/day `1.32`
  - `trailing_prevalence`: Brier `0.00470`, ECE `0.00076`, PR-AUC `0.8903`, F1 `0.8879`, FA/day `0.00`
  - **`markov_transition`**: **best Brier `0.00468`**, ECE `0.00101`, PR-AUC `0.8924`
  - **`logistic_hazard`** (with contemporaneous peer loss): **best PR-AUC `0.8934`**, Brier `0.00473`
  - **`ensemble_calibrated`**: **best F1 `0.8886`**, ECE `0.00082`, Brier `0.00475`, FA/day `0.01`
- **h = 15 / 30 / 60 min (honest disclosure):** `trailing_prevalence` (`0.00469–0.00470`) slightly outperformed `markov_transition` (`0.00475–0.00476`) and `ensemble_calibrated` (`0.00482–0.00484`) on Brier because one chronically failing probe (`part 6`) dominates positive events (`1,380/1,773` total event slots across the archive).
- **Continuous packet loss (h = 5 min, adaptive conformal 90% intervals):**
  - `persistence`: MAE `0.00676`, RMSE `0.07562`, Cov90 `0.9935`, Winkler `0.09509`
  - `state_space_kalman`: MAE `0.00676`, RMSE `0.05937`, Cov90 `0.9897`, Winkler `0.07424`
  - **`seasonal_trend`**: **best MAE `0.00441`** (−35% vs persistence across all horizons)
  - **`multivariate_peer_ridge`**: **best RMSE `0.05415`** (−28%), **best Winkler `0.07094`** (−25%), sharpest calibrated **Cov90 `0.9231`**.

### Secondary Public Transfer Datasets (first 1,000 dev/warm-up, next 3,000 chronological test)
- **`metro_traffic_hourly` (h=60m, `pos=212`):** `logistic_hazard` Brier **`0.05371`** (−31% vs `persistence` `0.07800`, −19% vs `trailing_prevalence` `0.06593`), PR-AUC **`0.3464`**; `ensemble_calibrated` ECE **`0.00317`**.
- **`appliances_energy_10min` (h=10m, `pos=188`):** `logistic_hazard` Brier **`0.03788`** (vs `0.05067` persistence, `0.05921` prevalence), PR-AUC **`0.5674`**.
- **`elec_demand_30min` (h=30m, `pos=67`):** `markov_transition` Brier **`0.00385`** (vs `0.00400` persistence, `0.02339` prevalence); `persistence` kept highest PR-AUC (`0.874` vs `0.8507`).

---

## 6. Genesis VI Historical Capability Preservation

Full JSON in [g6_preservation.json](g6_preservation.json). Every Genesis VI claim reproduced identically or faster:
- Synthetic causal diagnoses: **`816/864` (94.44%)** in `0.28s`.
- Conflicting-evidence controls: **`144/144` (100.00%)** in `0.08s`.
- Archived RIPE Atlas split + packed network signals: **`76,428/76,428`** exact windows (**`533/533` split + `533/533` packed**) in `3.36s`.
- Small-fleet reviews: **`44/44` core + `44/44` extended = `88/88`** in `1.39s`.
- Large-fleet reviews (up to 1,985 assets / 4,096 nodes): **`32/32` core + `32/32` extended = `64/64`** in `10.28s` (vs historical `10.86s`).

---

## 7. Worktrees Preserved (Contain Unique Diverged Commits)

Two pre-existing worktrees were inspected read-only and **intentionally left intact** because both hold unique commits diverged from `main`:
- `C:/Users/prana/OpsBlaze-Publish-20261228-125815` (`publish/omega-xvii-20261228-125815` at `8c0faa6`, 1,171 unique commits)
- `C:/Users/prana/OpsBlaze-RepoLens-Results/20261202-144436/OpsBlaze-candidate` (detached `3962b66`, 998 unique commits)

---

## 8. Engineering Checks, Coverage & Remaining Limitations

- Static/contract gates passed: `compileall`, Ruff (`F,W,B023,ISC004`), Bandit (`-ll`), `lint-imports` (6/6 contracts kept), `check_python_imports` (0 cycles across 1,090 modules / 3,015 edges), `check_migrations` (64 migrations, single head `0064_durable_agentic_defense`), `check_secrets` (2,144 tracked paths), `frontend` build (`tsc --noEmit && vite build`), `depcruise` (0 violations, 37 modules / 85 deps), and 72/72 Node contract tests.
- Targeted statement+branch coverage: `security_forecasting.py` **94%**, `evaluation/evolution.py` **91%**, `investigator/causal_engine.py` **77%** (partial suite of 12 files, 123 passed / 15 subtests passed). The **98% whole-backend statement and branch coverage target** and the **95% identifiable exact root-set target under `max_probes=4`** were **not** achieved and are reported honestly.
- Real enterprise production incident telemetry (distinct from RIPE Atlas counters, UCI/Monash series, and synthetic banking/telecom cases), external IdP/adapter/HA gates G1–G6, Linux POSIX symlink tests, and independent external evaluator custody remain open.

## 9. Exact Reproduction Commands (Windows PowerShell)

```powershell
# Core tests & Genesis VIII unit/adversarial tests
.venv\Scripts\python.exe -m pytest -q tests/test_genesis8_intelligence.py tests/test_genesis7_operational.py tests/test_genesis6_investigator.py tests/test_causal_intelligence.py

# Causal benchmark splits (uses .venv/g8/seeds.json verified against design.json commitments)
.venv\Scripts\python.exe -m scripts.genesis8_eval_protocol --split eval_disjoint_v1 --output .venv/g8/repro_v1.json --save-predictions
.venv\Scripts\python.exe -m scripts.genesis8_eval_protocol --split eval_disjoint_v2 --output .venv/g8/repro_v2.json --save-predictions
.venv\Scripts\python.exe -m scripts.genesis8_eval_protocol --split domain_transfer_v1 --output .venv/g8/repro_dom.json --save-predictions

# Real public predictive intelligence & mechanism-level SCM evaluations
.venv\Scripts\python.exe -m scripts.genesis8_forecast_eval
.venv\Scripts\python.exe -m scripts.genesis8_mechanism_eval
```
