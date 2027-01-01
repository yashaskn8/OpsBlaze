# Paired export evidence: calibrated observed state, not inferred causality

**Disposition: scoped offline research capability; not a default estimator.** In the preceding two independent temporal experiments, the observation-only model could recover some filtered graphs but could not establish recorder identity, hidden causes or all physical delays. A real separately collected raw counter is qualitatively different information. It allows the declared same-unit recorder recurrence to be checked instead of selecting a preferred latent explanation from one observation stream.

For a documented normalized first-order export, y(t) = phi y(t−1) + (1−phi) r(t), where r is a measured pre-export state and 0 ≤ phi < 1. Rearranging gives y(t)−r(t) = phi [y(t−1)−r(t)]. Per-row calibrated error bounds yield feasible intervals for phi; the algorithm chooses a pole from the first half only. It then checks the same pole against every available aligned pair and requires each chronological quarter to independently constrain the pole. The profile permits identity (phi=0); physical persistence already present in the measured raw state does not automatically become an export filter. Multiple separately calibrated channels are admitted atomically. A cascaded/unknown exporter, offset, sign-reversal, clock alias, nonstationary visible counterexample or insufficient time-paired data requires refusal.

Exact clock joins require increasing, finite, nonduplicated timestamps on the declared tick grid. The code never compresses missing ticks or shifts a source to make it fit. Once a profile is accepted, the optional graph comparator uses the actual independently measured raw value for that sensor; missing raw observations remain missing. No numerical interpolation, synthetic raw reconstruction, hidden parent detection or causal certificate. The caller's exact attestation flag is an external eligibility declaration, not cryptographic or causal validation. Same sensor, same units, calibrated clock, independent pre-export capture and relevant acquisition assumptions must be established outside this routine.

## Independent comparison

Frozen candidate SHA-256 `dc62639529c19d60da994a704eeb136406d339e93dc72c06799fbcad3cc00a5e`. Independently held 80-system controlled comparison: all **40/40 eligible** measurement profiles admitted with the correct pole; **0/40 invalid controls** admitted. Whole visible lag graph exact count **57/80 without paired telemetry → 68/80 supplied with the additional paired telemetry**. The measurement-profile gate and the graph endpoint are separate. This is not a gain in single-series exact graph recovery or external validation. Invalid supplied profiles retain the observation-only graph unchanged when its clock is valid. Impossible data/timestamp scopes cannot produce a new graph.

## Adversarial boundaries

Eight development tests include separate calibrated sensors, wrong units/offsets, duplicate and shifted clocks, contradictory nonstationary transfer, insufficient paired measurements, cascaded filters, physical persistence and two impossibility controls.

- An attacker or mistaken producer could reconstruct fake raw values from exported measurements and an arbitrary phi. This can mathematically pass if the caller falsely supplies the independent-provenance attestation. Without that attestation it is excluded. Therefore a successful fit cannot itself authenticate raw evidence.
- A true piecewise filter change can occur wholly in a raw-sensor outage. The remaining measured pairs can still fit one pole exactly. The receipt counts observed pairs and raw measurements, not unseen periods; it does not rule out hidden changes or informative censoring.
- A periodic or indistinguishable aliased signal cannot establish independent clock identity from correlation. A duplicate or incompatible observed clock is rejected but the acquisition contract remains essential.
- A different causal graph, hidden common inputs, or interventions may be consistent with the same raw/export traces. Neither the verified transfer profile nor its lag hypotheses authorize operational actions.

Run the standalone numerical checks with existing numerical research dependencies:

    python -m pytest --noconftest -q tests/test_genesis20_temporal_paired.py

No application, database, external service or machine state is modified. The earlier frozen A and B archives remain unchanged.
