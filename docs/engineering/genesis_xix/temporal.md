# Temporal propagation: adjudication

**Disposition: research only; reject a general replacement.** A first-order measurement filter can make one real delay appear to be two. Adding persistence and measurement dynamics to a matched observational model recovered 32 more complete graphs in 80 previously exposed sensor-filter simulations and 26 more in 80 matched physical-persistence simulations. It also broke two mixed-cause graphs. Independent evaluation subsequently showed that complete-window requirements lose useful graph edges under missing data. No production dispatch, safety default or certificate changed.

## Model and boundaries

Let L shift a series back one tick. Channel j records y; a candidate latent service state is s[j] = (1 − f[j]L)y[j]. On each target, fit

    (1 − rho[j]L)(s[j] − a[j]L s[j] − Σ b[u,k] L^k s[u]) = innovation[j].

A memory term a describes the modeled service, f an observation filter, and rho a disturbance. This form is related to [input–output polynomial identification](https://www.mathworks.com/help/ident/input-output-polynomial-models.html). The implementation compares an unfiltered system against bounded **one-sensor** alternatives, proposing candidate coefficients from observed autoregressive poles and outgoing transfer numerators. Greedy sparse conditional fits use comparable rows and penalize additional state, channels, lags and filter parameters. Equations without evidence for additional temporal structure keep the XVIII estimate. No oracle coefficient or generator label enters the estimator. It is not a general Kalman filter, joint latent graph solver or scalable deployment-ready engine.

A second real propagation delay can mimic a filter zero. Correlated shocks can mimic direction. Lower conditional RSS or a preferred parameterization does not identify an effect. Even the sign of the preferred topology can be observationally ambiguous. This module exposes an edge hypothesis, comparison margin, finite joint window count and nuisance parameters, never a causal certificate. A known independent pre-filter counter with documented calibration and timebase could discriminate otherwise-equivalent measurement hypotheses; it is not presumed available.

## Evidence

All 640 comparisons below are **exposed simulations**, not external natural incidents or fresh commissioning. Corrected state/measurement arms reuse underlying samples and are not independent populations. The target is an entire set of visible directed cross-channel lag triples, not anomaly recognition, true latent identity or source recovery. XVIII sparse and dense baselines are also included so the weakest baseline is not advertised as the incumbent.

| System / 80 each | XVIII innovations | Sparse VAR | Dense VAR | XIX profile | Fixed / broken vs innovations |
|---|---:|---:|---:|---:|---:|
| No hidden cause, direct | 80 | 13 | 2 | 80 | 0 / 0 |
| Hidden shared cause | 10 | 2 | 0 | 10 | 0 / 0 |
| Direct plus shared | 27 | 7 | 1 | 25 | 0 / 2 |
| Shared, equal persistence | 12 | 5 | 1 | 12 | 0 / 0 |
| Downstream sensor filtering | 11 | 5 | 0 | 43 | 32 / 0 |
| Physical persistence | 43 | 4 | 2 | 69 | 26 / 0 |
| Physical persistence, white innovations | 79 | 79 | **80** | 79 | 0 / 0 |
| Serial disturbances | 72 | 1 | 1 | 72 | 0 / 0 |

An earlier unconstrained replacement reached 33/80 filtered, 74/80 state but lost direct 80→78 and mixed 27→19. Rejected; these are disclosed development comparisons, not extra independent trials. Reviewed the distinction between physical persistence transmitted to children and a recorder filter applied afterward before coding.

**Independent within-team evaluation:** 62/112 to 65/112 exact on separately frozen controlled systems. All three additional exact graphs were in filtered systems. Overall edge F1 fell from 91.51% to 87.16%. On 16 overlapping-latent systems with missing observations, joint-window insufficiency yielded no profile (0/56 true lag triples vs native 53/56). The experimental profile costs more CPU. These endpoint disagreements rule out standard deployment. The panel is now exposed; it was not used to change the frozen candidate. No full-graph recovery claim on hidden causes and no real-service validation.

## Running it

From repository root with the repository's numerical research dependencies installed:

    python -m scripts.genesis19_temporal_eval docs/engineering/genesis_xix/temporal_replay.json
    python -m pytest -q tests/test_genesis19_temporal.py tests/test_genesis18_delay.py tests/test_genesis18_hidden.py

The [protocol](temporal_protocol.json) pins source and seeds before substantive development; the [matched replay](temporal_replay.json) includes per-family TP/FP/FN, F1, paired bootstrap intervals, CPU times and aggregate identities. Results were run on Linux with one OpenBLAS thread. Not a native Windows, live, external laboratory or production qualification. No complete multi-lag XV–XVIII raw seed replay was possible from the public aggregate alone; the original 240/240 target-inclusion report is not a new result. Original runtime discovery is unchanged.

## A different endpoint: locating memory on an instrumented chain

The full-graph model's all-channel missing-data veto motivates the [conditional chain probe](../../../scripts/genesis19_temporal_probe.py). It does not replace or fill gaps in the 112-system result. The input is a declared, synchronized, exogenously driven, single-path source → focal counter → child chain with known lags, a stable measurement protocol, no additional child memory or bypass, and plausibly noninformative missingness. These assumptions require independent operational evidence. Setting the scope flag does **not** verify the assumptions. When metadata is absent, decline.

In the first chronological third, estimate the upstream innovation from past upstream measurements only. At the known earliest response and one tick later, estimate the two impulse-response moments for each channel. Use pairs present at exactly the specified clock ticks; each measurement retains its own pair counts. Unrelated missing channels do not veto a result. Physical-state memory raises or lowers both downstream and focal tails relative to the source, whereas export-only smoothing changes the focal sensor tail without transmitting it. This argument fails if another path, upstream confounding, child memory or unknown timing contributes a matching tail. Independent observed disturbances are not required to be white. See [Jordà on horizon-specific projections](https://www.aeaweb.org/articles?id=10.1257/0002828053828518) for methodological background, not evidence of this implementation's performance.

The method compares uncertainty intervals from consecutive blocks of moment sums. On a **second, separately frozen 100-system synthetic panel**, it preferred the correct mechanism on 16/20 physical and 16/20 filtered cases. In these 40 eligible cases, 32 correct, 8 abstentions and zero wrong. Outside the two strong panels, it abstained on 20/20 weak-path controls and 20/20 invalid-scope controls, but made a **spurious physical-state preference on 1/20 no-memory controls**. Not a production certificate, not a general temporal score, not 95%, and not an external evaluation. Failure to reject equality of two tail responses is not evidence of practical equivalence. A future equivalence test needs an operationally meaningful tolerance and independent prospective qualification, not a threshold selected from these answers. The externally fixed scope and the false preference rule out promotion. Code remained unchanged after the two sealed comparisons.

The unchanged native multi-lag entry point also ran on [a disclosed reseed of the same 10 prior generator families](temporal_native_preservation.json): 240/240 designated target-inclusion checks, zero extras, 24/24 feedback pairs, 2.63 CPU seconds on the cloud runner. This checks compatibility on a same-generator replication; it is neither exact reproduction of unavailable original seed bytes nor a construction-disjoint causal result.
