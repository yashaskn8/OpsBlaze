# RCAEval Benchmark Report (`re1-ob`)

## December 18, 2026 reproducibility check

GitHub Actions [run 50312533022](https://github.com/yashaskn8/OpsBlaze/actions/runs/50312533022)
reproduced the frozen `sustained_shift` result at `d2687fc0` using all 125 published
`re1-ob` development cases. Service top-1 was **116/125 (92.8%)**, top-3
**119/125 (95.2%)**, top-5 **125/125 (100%)**, and indicator top-1
**103/125 (82.4%)**. All nine first-choice misses were packet-loss cases
(**16/25** top-1); checkout or recommendation latency led in each miss.
No ranking improvement is claimed. The workflow now checks complete case
coverage and guards the frozen overall and packet-loss development scores.
Next: verify whether dependency traces resolve this ambiguity on a separate
trace-bearing dataset with a frozen candidate. Do not tune on previously
reported holdouts or treat this result as production or independent G4/E5 evidence.

## Blind larger-system rerun (December 18, 2026)

GitHub Actions [run 50314588246](https://github.com/yashaskn8/OpsBlaze/actions/runs/50314588246)
scored the unchanged ranker at `213d9a20`, using recorded telemetry from the public
systems, not their source code or production incidents. Inference ran offline as
an unprivileged user without access to answer keys. All 250 cases were ranked.

| Dataset | Service top-1 | Service top-3 | Service top-5 | Indicator top-1 | Packet-loss service top-1 |
|---|---:|---:|---:|---:|---:|
| Train Ticket | 98/125 (78.4%) | 121/125 (96.8%) | 123/125 (98.4%) | 62/125 (49.6%) | 13/25 |
| Sock Shop | 118/125 (94.4%) | 124/125 (99.2%) | 125/125 (100%) | 67/125 (53.6%) | 20/25 |

The scores matched the earlier runs. The Train Ticket SHA-256 below was
corrected using the value computed from the archive after its publisher MD5
matched. This is a reproducibility check, not an unseen holdout or a ranking
improvement. Next: test automatic dependency-trace corroboration on separate
telemetry; do not tune against the miss list from these cases.

## Metrics-only missing-sample comparison (December 18, 2026)

[Paired run 50319921850](https://github.com/yashaskn8/OpsBlaze/actions/runs/50319921850)
tested the opt-in timestamp-aware variant at `6ed3d43` against `8ec45c8` on the
same 250 previously exposed Train Ticket and Sock Shop cases. All 250 cases
were ranked by both arms. Service top-1 was unchanged at **216/250 (86.4%)**:
Train Ticket **98/125**, Sock Shop **118/125**, and Train Ticket packet loss
**13/25**. No case changed from a correct to incorrect first choice or vice
versa. The regression fixtures establish correct handling of sample gaps;
the paired run does not justify promoting this strategy or claiming improved
diagnosis on new telemetry.

## Scope & Protocol Integrity

- **Dataset evaluated**: Published `RCAEval` `re1-ob` (`online-boutique.zip`, 125 cases: 25 each of `cpu`, `mem`, `disk`, `delay`, `loss`), pinned upstream revision [`3c3e25f3f50a511beb777117b63ead4acb8fdf5a`](https://github.com/phamquiluan/RCAEval).
- **Blind task view**: Evaluated via `RCAEval.agent export` / `RCAEval.agent evaluate --report-chance` with immutable SHA-256 manifest verification (`backend/evaluation/rcaeval_blind.py`).
- **Holdouts protocol**: `re1-ss` and `re1-tt` remained completely untouched during all `re1-ob` development ablations; code and parameters were frozen at commit `4b33dc8` prior to downloading the Zenodo holdout archives for single-shot blinded evaluation below (still local execution; external third-party `G4` custody remains blocked).

## Quantitative Results (`re1-ob`, `n = 125`)

| Method / Window Mode | Service AC@1 | Service AC@3 | Service AC@5 | Service Avg@5 | Service MRR | Median Rank | Ind. AC@1 | Ind. Avg@5 | Ind. MRR | Wall Time |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Prior OpsBlaze `temporal` (`60s/30s`, CI `46847112720`) | 0.728 | 0.864 | 0.952 | 0.8560 | 0.8088 | — | 0.512 | 0.6832 | — | 4.826 s |
| Upstream BARO (`standard` window, CI `46847112720`) | 0.736 | 0.928 | 0.984 | 0.8960 | 0.8387 | — | 0.624 | 0.7920 | — | — |
| **Candidate `sustained_shift` (`standard`, commit `b599185`)** | **0.928** | **0.952** | **1.000** | **0.9632** | **0.9493** | **1** | **0.808** | **0.8912** | **0.8674** | **11.002 s** (`0.088 s/case`) |

### Per-Fault Breakdown (`sustained_shift` vs Prior Baselines)

| Fault Type (`n = 25` each) | OpsBlaze `temporal` AC@1 | Upstream BARO AC@1 | `sustained_shift` AC@1 |
|---|---:|---:|---:|
| `cpu` | 0.60 | 0.92 | **1.00** |
| `mem` | 0.76 | 0.96 | **1.00** |
| `disk` | 0.92 | 0.72 | **1.00** |
| `delay` | 0.92 | 0.64 | **1.00** |
| `loss` | 0.44 | 0.44 | **0.64** |

## Key Algorithmic Fixes Implemented (`b599185`)

1. **Equal-window & zero-fill preservation**: Added `--window-mode standard` in [backend/evaluation/rcaeval_blind.py](../../backend/evaluation/rcaeval_blind.py) and skipped blank CSV cells without zero-filling missing values.
2. **Bounded zero-baseline scale floor**: Added `sustained_shift_indicator_score` in [backend/evaluation/telemetry_benchmark.py](../../backend/evaluation/telemetry_benchmark.py) flooring robust scale by `max(iqr, mad, relative_floor * base_mag, floor)` using `q75(|pre|)` and `iqr` so constant-zero baselines do not explode on minor noise.
3. **Sustained shift & onset earliness precedence**: Weighted sustained post-onset deviation magnitude (`median_shift`, `q75_dev`, rolling sustained window) with bounded propagation earliness (`early_weight=0.45`, `early_horizon=60`).
4. **Backward compatibility & verification**: Preserved `--strategy temporal --window-mode fixed` defaults and verified 63/63 ranking tests plus 24/24 targeted mutation kills ([`MUTATION_AND_COVERAGE_REPORT.md`](MUTATION_AND_COVERAGE_REPORT.md)).


## Controlled Ablations on `re1-ob` (`n = 125`, Dev Only; Holdouts Untouched)

All variants used the pinned SHA-256 blind task manifest and identical CSV parsing before freezing parameters:

| Variant (`sustained_shift`, `standard` window) | Service AC@1 | Service AC@3 | Service AC@5 | Service Avg@5 | Service MRR | Ind. AC@1 | Loss AC@1 | Decision |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Baseline (`early_weight=0.45, early_horizon=60, persistence=5`) | 0.928 | 0.952 | 1.000 | 0.9632 | 0.9493 | 0.808 | 0.64 | Superseded |
| **`early_weight=0.80, early_horizon=30` (Candidate Frozen)** | **0.928** | **0.952** | **1.000** | **0.9648** | **0.9507** | **0.824** | **0.64** | **ADOPTED (policy params)** |
| `early_weight=0.65, early_horizon=30` | 0.928 | 0.952 | 1.000 | 0.9648 | 0.9507 | 0.824 | 0.64 | Tied simpler |
| `early_weight=0.90, early_horizon=30` | 0.928 | 0.952 | 1.000 | 0.9648 | 0.9507 | 0.816 | 0.64 | Lower ind AC@1 |
| `early_weight=1.00, early_horizon=20` | 0.928 | 0.952 | 1.000 | 0.9632 | 0.9493 | 0.824 | 0.64 | Lower Avg@5 |
| `early_weight=0.80, early_horizon=30 + tail_q90 (w=0.25)` | 0.928 | 0.952 | 1.000 | 0.9664 | 0.9520 | 0.808 | 0.64 | Rejected (`ind_ac1` regression) |
| `early_weight=0.80, early_horizon=30 + svc_boost (w=0.20)` | 0.928 | 0.952 | 1.000 | 0.9664 | 0.9520 | 0.824 | 0.64 | Rejected (depends on `_` naming) |
| `persistence=3` / `persistence=8` | 0.920 | 0.952 | 1.000 | 0.9616 | 0.9453 | 0.808 | 0.60 | Rejected (`loss_ac1` drop) |
| `rel_floor=0.02` / `rel_floor=0.10` | 0.896 / 0.920 | 0.952 / 0.944 | 1.000 | 0.9584 / 0.9600 | 0.9347 / 0.9447 | 0.784 / 0.792 | 0.56 / 0.60 | Rejected |

- **Error Analysis of All Remaining 9 `re1-ob` Service Misses**: All 9 misses (`re1-ob-0029`, `0047`, `0059`, `0070`, `0078`, `0094`, `0095`, `0103`, `0110`) are `loss` injections where upstream/caller services (`checkoutservice_latency`, `recommendationservice_latency`, `frontend_latency`) exhibit larger and often earlier post-onset RPC timeout amplification than the packet-loss target itself without distributed trace edges. Upstream BARO likewise missed 8 of these 9 cases on `re1-ob` (`baro` hit only `re1-ob-0070`).

## Frozen Holdout Protocol (Preregistered Prior to Opening `re1-ss` and `re1-tt`)

- **Frozen code & policy parameters**: Committed at the freeze commit before downloading `re1-ss` (`sock-shop-2.zip`) or `re1-tt` (`train-ticket.zip`):
  - Candidate CLI: `--strategy sustained_shift --window-mode standard --window 60 --horizon 30 --persistence 5 --threshold 3.5 --relative-floor 0.05 --floor 0.000001 --early-weight 0.80 --early-horizon 30`
  - Comparators: legacy `temporal` (`--window 60 --horizon 30 --persistence 3 --threshold 6 --relative-floor 0.01 --floor 0.000001`) and upstream `BARO` (`baro_agent.py` on `standard` window, upstream SHA `3c3e25f3f50a511beb777117b63ead4acb8fdf5a`)
- **Blinded evaluation**: Export with `RCAEval.agent export --dataset re1-ss` and `re1-tt`; score with `RCAEval.agent evaluate --report-chance` and 95% Wilson/bootstrap confidence intervals; zero post-hoc tuning on holdout outcomes.


## Frozen Holdout Evaluation Results (`re1-ss` & `re1-tt`, Preregistered at Commit `4b33dc8`)

Verified official Zenodo MD5/SHA-256 archives before blinded `RCAEval.agent export` and single-shot `RCAEval.agent evaluate --report-chance` evaluation (zero post-hoc parameter tuning):

- **`re1-ss` (`sock-shop-2.zip`, `n = 125`)**: MD5 `75c8c577be9671692330eb9dc220a1b3`, SHA-256 `1dd8b65e652e796f383070a32588e221a2cdc53dcd98120c8603cd128bd3024f`.
- **`re1-tt` (`train-ticket.zip`, `n = 125`)**: MD5 `d585407d184e8da50bf9d01cd0fc928b`, SHA-256 `f06f8bb81a2e1ddfc57439a89e0c989a87844d83f1345a1e44ea6ba04506f4a0`.

| Dataset (`n = 125`) | Method | Service AC@1 | 95% Wilson CI (AC@1) | Service AC@3 | Service AC@5 | Service Avg@5 | Lift@5 | Ind. AC@1 | Wall Time |
|---|---|---:|---|---:|---:|---:|---:|---:|---:|
| **`re1-ob` (Dev ref)** | **`sustained_shift` (`w=0.80, h=30`)** | **`0.928`** | — | `0.952` | **`1.000`** | **`0.9648`** | `0.74` | **`0.824`** | `12.58 s` |
| **`re1-ss` (Holdout)** | **`sustained_shift` (`w=0.80, h=30`)** | **`0.944`** | **`[0.8889, 0.9726]`** | **`0.992`** | **`1.000`** | **`0.9824`** | **`0.71`** | **`0.536`** | `13.55 s` |
| `re1-ss` (Holdout) | Legacy `temporal` (`60s/30s`) | `0.912` | `[0.8493, 0.9502]` | `0.976` | `0.976` | `0.9568` | `0.68` | `0.424` | `4.16 s` |
| `re1-ss` (Holdout) | Upstream `BARO` (`3c3e25f`) | `0.848` | `[0.7748, 0.9005]` | `0.992` | `1.000` | `0.9600` | `0.69` | `0.440` | `7.64 s` |
| **`re1-tt` (Holdout)** | **`sustained_shift` (`w=0.80, h=30`)** | **`0.784`** | **`[0.7040, 0.8471]`** | **`0.968`** | **`0.984`** | **`0.9280`** | **`0.88`** | **`0.496`** | `38.65 s` |
| `re1-tt` (Holdout) | Legacy `temporal` (`60s/30s`) | `0.064` | `[0.0328, 0.1212]` | `0.264` | `0.592` | `0.3088` | `0.26` | `0.024` | `9.63 s` |
| `re1-tt` (Holdout) | Upstream `BARO` (`3c3e25f`) | `0.560` | `[0.4725, 0.6439]` | `0.808` | `0.904` | `0.7792` | `0.73` | `0.296` | `26.80 s` |

- **Aggregate Across All 375 Cases (`re1-ob` + `re1-ss` + `re1-tt`)**: Candidate `sustained_shift` achieved **mean Service AC@1 `0.8853` (`332 / 375`)** vs upstream `BARO` **`0.7147` (`+17.1 pp`)** and legacy `temporal_60_30` **`0.5680` (`+31.7 pp`)**. Note: holdouts were executed locally under the blinded CLI harness; independent third-party custody (`G4`) remains externally blocked.


## Step 3 Dependency-Aware `RE2-SS` & Unseen Synthetic Qualification (`e9f4006`)

Executed single-shot frozen evaluation at `e9f40064a00945f761e3f2064afdfa86abcfa8a0` (`phase3-rca-report.json`):

- **`re2-ss` (90 cases across `cpu`, `mem`, `disk`, `socket`, `delay`, `loss`, `15` each; archive SHA-256 `7aff9a3a0df7e2febbce4f75f0b7ba332da943aacadbffe6d5113a588ef6e295`)**:
  - **`dependency_sustained_shift`**: **`AC@1 = 0.9333`** (`95%` Wilson CI `[0.8621, 0.9691]`), **`AC@3 = 0.9889`**, **`AC@5 = 1.0000`**, **`Avg@5 = 0.9756`**, `Lift@5 = 0.7033`, indicator `AC@1 = 0.5778` / `Avg@5 = 0.7822`, wall time `16.519 s` (`0.184 s/case`), `abstentions = 0`, `unsupported_conclusions = 0`.
  - Per-fault `AC@1`: `cpu = 1.00`, `mem = 1.00`, `socket = 1.00`, `disk = 0.9333`, `loss = 0.9333`, `delay = 0.7333` (`Avg@5 = 0.9067`).
  - Upstream `BARO` comparator on `re2-ss`: `AC@1 = 0.0667` (`[0.0309, 0.1379]`), `Avg@5 = 0.7422` (`6.981 s`).
- **Unseen Synthetic Multi-Hop Topologies (`seed=20261202`, `50` fault + `10` benign abstention cases)**:
  - **`dependency_sustained_shift`**: **`top_1 = 1.0000`** (Wilson CI `[0.9286, 1.0000]`), **`top_3 = 1.0000`**, **`mrr = 1.0000`**, **`benign_unsupported_conclusions = 0`** (vs `sustained_shift` `top_1 = 0.4800`, `baseline` `top_1 = 0.1200`, `temporal` `top_1 = 0.0400`).
  - Local execution only; external third-party `G4` evaluation custody remains blocked.

### Direction-consistent metrics-only candidate

The absolute-deviation detector counted alternating high and low excursions
as one sustained shift. Those symptoms could outrank a smaller, genuinely
persistent change. An opt-in `--directional-shift` policy scores sustained
increases and decreases separately and requires contiguous one-second
observations. It keeps the stronger direction without combining opposite-side
excursions. This does not detect variance-only faults by itself.

The paired workflow compares the gap-aware baseline at `158bb42` to the
directional candidate with identical Train Ticket and Sock Shop inputs.
Both arms run without labels, case-specific hints, or network access. The
scorer checks every case and matches the input hashes between arms. These
250 cases are development data; a gain there would not qualify the candidate
for default use without a separate held-out measurement.

Verified result: [paired run 50346812380](https://github.com/yashaskn8/OpsBlaze/actions/runs/50346812380)
compared baseline `158bb42` with candidate `68fadb1`. All 250 cases were
ranked in each arm. Top-1 was 216/250 (86.4%) in both: Train Ticket 98/125
and Sock Shop 118/125. Packet-loss top-1 stayed at 33/50 (13/25 and 20/25).
Top-3 stayed 245/250; top-5 fell from 248/250 to 247/250 due to one Sock
Shop case. NO VERIFIED ACCURACY IMPROVEMENT; default remains unchanged.

### Runtime dependency-cycle regression

The runtime causal investigator no longer treats a service as reachable from
itself. For mutually reachable services, it emits directional propagation
only when measured onsets are separated by more than the existing two-second
tolerance. Generic application failures with missing or indistinguishable
onsets in a cycle are reported as unresolved instead of actionable roots.
This is a runtime graph fix, not a change to the offline RCAEval candidate.

### Bottleneck experiment: early origin evidence vs. later symptoms

Packet loss accounted for 17 of the 34 missed top-1 diagnoses in the last
250-case paired replay (Train Ticket 12/25 missed, Sock Shop 5/25 missed).
The standard-window ranker used up to ten minutes of post-onset observations;
the CLI horizon by itself did not limit the observations that could dominate
ranking. In a regression fixture, this lets a large late symptom outrank a
smaller sustained early signal. The opt-in onset-window policy gives sustained
changes within the existing declared horizon priority, then retains later
candidates and falls back to the full ranking when early evidence is absent.
It uses actual timestamps and does not stitch samples across gaps.

The paired workflow holds input and ranking parameters fixed and audits
aggregate network-counter header coverage in the archive and official blind
view. The audit never reads or emits labels and supplies no features to the
ranker. It distinguishes a potential input-signal gap from a ranking failure;
a header match alone does not establish useful measurements. No default
ranking changes are made.

The onset-window experiment [regressed on the real development replay](https://github.com/yashaskn8/OpsBlaze/actions/runs/50350639986):
top-1 216/250 → 138/250; packet-loss top-1 33/50 → 21/50. The same run
found drop/loss-like headers in 250/250 raw files and 0/250 official blind metric
files. It did not establish usable values or counter ownership.

### Supplemental packet-counter ablation

The paired control and candidate run the same OpsBlaze commit on identical
frozen input bytes, with only `--packet-counters` toggled. An isolated
exporter projects only numeric timestamped pairs of explicit cumulative
packet and dropped-packet counters for known service names; the raw CSV and
answer files are not visible to either arm. Candidate support requires
traffic in both windows and repeated incident drop-fraction increases above
baseline. Resets, gaps, a single jump, mismatched or missing series, and flat
or merely busier traffic cannot add support. A confirmed signal can add at
most 25% to an already anomalous service, never create a candidate. The
workflow reports header, sample, usable-pair and applied-support coverage
even if no usable measurements are recovered. This opt-in experiment does
not change official-benchmark or production defaults.

### Recorded request-failure evidence ablation (RE2-OB)

The opt-in `--trace-failures` policy compares explicit span failure fractions
before and after onset on the same caller/callee edge. It requires observed
parents in the same trace and adequate status coverage in both windows.
Incomplete traces, missing statuses, conflicting spans, and unknown status
values cannot add corroboration. A qualifying edge adds at most 20% to an
already ranked callee; it does not create a candidate or change the default.

The paired workflow uses the same commit and blind inputs in both arms and
checks their metrics and trace hashes. RE2-OB is a separate public
development dataset, not directly comparable with the RE1 results above.
