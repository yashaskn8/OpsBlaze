# Three-day recorded drive failure trial

This offline experiment tests whether a model that accounts for the duration of each device state and interruptions in observation can rank more first failures within the existing warning budget. The primary comparison is `exact` against `survival`. The `rounded` arm isolates the effect of SMART188 input precision. None of the models drives runtime actions.

## Evidence and scope

The accessible Backblaze cache contained the base eleven SMART fields. The earlier enriched training panels and fitted semi-Markov checkpoints were unavailable. This run therefore retrains the Genesis XXIII survival model and both candidates on the same January 1–20, 2025 source dates. It cannot establish superiority over the richer Genesis XXIX model, or replicate the published May and July scores. The chronological comparison tests transfer across dates and allows returning drives.

The loader checks the pinned Q1 Parquet digest, then reads only the twenty January training row groups. It verifies member dates, counts, required identities, binary failure records, capacity type, signed 64-bit SMART columns, missing-value bounds and unambiguous device days. The original cache was produced by a legacy parser. Precision here is relative to the stored integers. The [source analysis](../forecast_exact/smart_exact_numeric_source.md) explains the separate source parsing and model conversion risks.

## What changes

- The baseline uses its original sampled consecutive observation periods, including partial follow-up at the end of training. The candidates use origins with a complete three-day administrative window. A dated failure counts even after a gap. An origin with neither a recorded failure nor complete follow-up exits at the first missing day. This retrospective classification estimates recorded outcomes. It cannot identify latent failure times during missing observations.
- The model uses up to fourteen preceding days within each device and model epoch. It measures how long each of five channels has remained unchanged, how often it increased and how many comparisons were possible. Missing readings end the corresponding spell. A separate count includes only prior calendar gaps bracketed by observations within the window.
- The original survival covariates remain common to all arms. The two candidates differ only in whether the ten additional [neutral SMART188 features](../forecast_exact/neutral_token_qualification.md) compare signed 64-bit values or float32 projections. Numeric direction carries no assumed vendor meaning.
- Each delay has an estimated probability of unresolved exit and a conditional probability of recorded failure given no exit. The model subtracts exiting mass from the surviving population, accumulates failure incidence and carries survivors into the next delay. It retains all terminal periods and samples 2.5% of other periods. The exit fit gives retained failure controls weight 0.025. The conditional failure fit excludes exits. Both fits correct the sampled odds by multiplying by 0.025. Calibration remains unproven.

## Disposition and evidence

The experimental models and their training scripts were rejected and retained locally. The public [scorecard](grade_forecast.json) reports the actual issues, missed events, censoring and paired uncertainty. The [source audit](signal_audit.json) records the normalized candidate code digests and the independently reconstructed complete warning ledgers as aggregate hashes and counts. No drive identifiers or fitted objects are distributed.

The [source data](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data) came from the January 2025 and September 2026 daily members. A separate re-projection using exact int64 fields matched all sixteen cached columns across the January training dates. To audit a local directory of verified daily Genesis XXIX projections, run `python -m scripts.target_recovery_observability <folder> 2026-09-14 17 7` or use `2025-01-01 20 0` for the training period. The last number gives the first target day relative to the first file.

The frozen run used scikit-learn 1.9.1. The local receipt digest was `8212c05cd4e7e551df07c18fa1aee1544a3961a1a19aa1b2a766e2d9cc3a47de`. It includes machine-dependent timings. Training took 133.68 seconds and peaked at 1,223,249,920 bytes of working set. Of 393,274 candidate training periods, 609 had recorded failure and 4,733 ended in unresolved exit. Periods overlap across origins. The SMART188 precision change affected 19 sampled periods, including two failure periods. These counts describe training and give no estimate of held recall.
