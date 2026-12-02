# RCAEval Benchmark Report (`re1-ob`)

## Scope & Protocol Integrity

- **Dataset evaluated**: Published `RCAEval` `re1-ob` (`online-boutique.zip`, 125 cases: 25 each of `cpu`, `mem`, `disk`, `delay`, `loss`), pinned upstream revision [`3c3e25f3f50a511beb777117b63ead4acb8fdf5a`](https://github.com/phamquiluan/RCAEval).
- **Blind task view**: Evaluated via `RCAEval.agent export` / `RCAEval.agent evaluate --report-chance` with immutable SHA-256 manifest verification (`backend/evaluation/rcaeval_blind.py`).
- **Holdouts untouched**: `re1-ss` and `re1-tt` remain completely untouched locally. These results cover development evaluation on `re1-ob` only and carry no `G4` promotion eligibility.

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
