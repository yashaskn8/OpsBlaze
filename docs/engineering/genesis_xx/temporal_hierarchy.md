# Evidence hierarchy: actual measurements, conditional derivations, and hypotheses

**Disposition: useful restricted research capability, no default replacement.** Additional independently calibrated raw/export measurements improve graph identification under some controlled conditions. Joint state/AR-disturbance comparison can support alternative lag structures, but does not establish causal direction, hidden sources or validity of the external acquisition contract.

E applies three explicit evidence tiers; it never guesses the tier from model scores:

1. **Observed only**: invalid or absent external raw calibration retains A's observation-only hypothesis for valid clocks. No inferred raw values.
2. **Measured calibrated raw**: when C's same-unit, same-clock recurrence check accepts genuine independently documented raw pairs, use actual measured raw values. If exporter recurrence metadata is absent, unstable or contradictory, no missing raw value may be derived. Each accepted raw channel's unavailable samples remain unavailable.
3. **Conditional exact inverse**: a second, independently supplied full-interval stable recurrence declaration and explicitly known normalized pole phi in [0,0.95] can justify r(t)=[y(t)−phi y(t−1)]/(1−phi). The estimator must corroborate that *declared*, not inferred, recurrence against all available measured pairs. Only existing exact-clock export pairs can supply a derivation. No invented timestamps, missing export interpolation, or overwrite of genuinely measured raw values. A contradiction in any paired channel blocks all suggested derived values. Near-unit filters amplify errors; the current scope assumes an exact recurrence, not an arbitrary noisy filter.

Each result records measured and derived sample counts separately. Conditional inverse samples are derived—not independently observed data. The external recurrence must cover the entire time range; a fit cannot prove behavior during unobserved raw outages. One explicit test demonstrates that a false stable-protocol assertion can produce incorrect missing-period derivations while observed pairs fit. Without that separate declaration, all such gaps remain missing. Neither a Boolean nor a numerical fit authenticates telemetry.

The graph lane then compares A's gap-aware and dense candidate supports to the corrected native graph using D's joint physical-state and disturbance-memory loss, on equal observed windows and purged chronological folds. No inferred measurement pole is readmitted after calibrated raw replacement. Competing structures remain hypotheses: no operational dispatch or causal certificate. This support comparison is conditional on pre-proposed structures and is not independent qualification itself.

## Frozen candidate and tests

`scripts/genesis20_temporal_hierarchy.py` SHA-256 `4a2623c75687ad2ad1174de70ff8745d07bc91448ce6205209dfe627fd52456f`. Five focused adversarial tests passed, including two simultaneous filtered sensors, physical/AR disturbance dynamics, real repeated lag, raw outages, clock gaps, contradictory declarations, missing protocol, duplicate time, and the false-attestation counterexample. Enhanced Ruff checks passed. Previous A/B/C/D frozen files are unchanged.

## Disclosed stress systems (not unseen)

All 16 authored plants include simultaneous physical memory, colored innovations, two export filters, multiple real lags, missing raw/export observations and clock gaps. On independently declared true stable exact recurrence in these simulations, 3,249 missing raw-state samples were conditionally derived; zero observed/reconstructed value errors above 1e−8, largest absolute floating-point residual 2.11e−15.

| Estimator | Exact /16 | TP | FP | FN |
|---|---:|---:|---:|---:|
| A, original observations only | 5 | 77 | 28 | 3 |
| C, actual raw measurement only | 0 | 45 | 9 | 35 |
| Native, same prepared inverse table | 3 | 79 | 22 | 1 |
| A, same prepared inverse table | 3 | 79 | 22 | 1 |
| D, same prepared inverse table | 3 | 80 | 23 | 0 |
| Local dense, same prepared inverse table | 11 | 80 | **7** | 0 |
| E, calibrated hierarchy | 11 | 80 | 8 | 0 |

E improves over the A same-input comparison on this disclosed challenge, but simple dense conditional fitting has the same exact score and one fewer false edge. Do not claim dominance over the strongest comparator. See [matched hierarchy stress receipt](temporal_hierarchy_development.json) and [extra same-information baselines](temporal_hierarchy_extra_baselines.json).

## Independent 96-system comparison

The independently created, frozen 96-system panel produced **64/96 exact with observation-only A, 82/96 with C's actual calibrated raw pairs, 82/96 with A on E's prepared data, and 82/96 with E**. Conditional inverse derived 3,864 samples in permitted profiles, with zero invalid derivations. A had TP480/FP37/FN0 (edge F1 96.29%); C, E and prepared-A each had TP480/FP14/FN0 (edge F1 98.56%). The three paired/qualified routes also matched the same exact count in every family. This gives no additional complete-graph gain from the hierarchy over the simpler paired evidence C. Preserve the provenance/scope capability as an experimental transformation; reject a generic accuracy replacement.

## Replay

    python -m scripts.genesis20_temporal_hierarchy_eval OUTPUT.json
    python -m scripts.genesis20_temporal_hierarchy_extra EXTRA.json
    python -m pytest --noconftest -q tests/test_genesis20_temporal_hierarchy.py

The exact inverse has not been promoted for real noisy telemetry, undocumented recorder changes, or arbitrary causal graph identification. No live actions, runtime defaults, UI or deployment changes.
