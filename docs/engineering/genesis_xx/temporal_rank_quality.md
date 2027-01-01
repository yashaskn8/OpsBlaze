# Temporal average-tie rank correction

Production baseline backend/investigator/temporal_latent.py SHA-256 114f2f0611ed11dfe4b4d18ea40b7f3115b352561a2aa42731812a1523913b1b. The previous _spearman_1d assigned unique ordinal ranks by stable sort even when measured values were identical. Therefore equally quantized observations acquired spurious ordering from their row positions. Two constant series returned correlation 1.0. Reversing a tied monotone series also distorted its rank magnitude.

A concrete independent-binary-telemetry control (NumPy RNG seed 27, 90 rows × 2 channels, max lag 2) reproduced a false nonlinear lag edge 1→0 at delay 2. The old tied ordinal correlation was 0.508506, while the actual average-tie correlation was 0.2718804383, below the existing 0.28 nonlinear gate. Correcting the rank computation removes that unsupported edge without changing the gate or other thresholds.

The updated production file SHA-256 d97d0aa0f4fa575ddc727e5088622c329e14f2bf003d2b1ed82274c1428eb552 imports the single shared helper backend/investigator/rank_statistics.py:average_ranks_1d, separately owned by the topology worker and frozen SHA-256 f7429cf823b8bb6e08a5cf6feb73215e88a059dac736d8a094ce9530517abded. It guards unsupported nonfinite/non-vector/mismatched-length input, preserves the existing minimum 12 samples, assigns ties their average ranks, and returns zero for undefined constant-series correlation. No new dependency or duplicated ranking implementation.

The same 11 focused controls failed 11/11 at baseline and passed 11/11 after correction. Their oracle independently counts values less/equal to each observation, rather than copying sort logic. Eight random tied-pair populations also check invariance to common row permutations. The corrected standalone temporal numerical suites passed **32 tests**, inclusive of the 11 new tie regressions. The checked-in Genesis XVI multi-lag numerical test function, executed in isolation from its unavailable unrelated ORM dependency, also passed all seven existing lag-2/5, missing, irregular, feedback, nonlinear and null cases. This is not a claim that the full ORM-integrated suite ran; its collection failed due missing SQLAlchemy in this isolated environment. W6 independently passed rank oracle and parity qualification.

This addresses a real numerical defect, not a new unrestricted causal-accuracy claim. It does not fix the prior missing-series whitening/zero-fill behavior, timestamp-binning limits, observational equivalence or any of the rejected research solvers.

## Matched disclosed rank-defect reproduction

All 384 synthetic controls completed with pinned before/after implementations and the same observations. The structural null and delayed labels are explicit generator facts, not independently verified natural incidents.

| 128 each | Old exact | Corrected exact | Old TP/FP/FN | Corrected TP/FP/FN |
|---|---:|---:|---|---|
| Independent binary null | 105 | 126 | 0/24/0 | 0/2/0 |
| Quantized delayed response | 115 | 127 | 127/13/1 | 127/0/1 |
| Continuous delayed response | 128 | 128 | 128/0/0 | 128/0/0 |

33 incorrect exact graphs repaired; none broken. This is the measurable effect of the numerical tie bug on the disclosed controls, not a general causal accuracy score. The [raw matched result](temporal_rank_development.json) pins source and every input-family digest.

Replay from repository root with the exact previous source:

    git show 61c4666a9cd7e175021cec8d95e735da6501b637:backend/investigator/temporal_latent.py > /tmp/temporal_baseline.py
    python -m scripts.genesis20_temporal_rank_replay /tmp/temporal_baseline.py RESULT.json

The replay checks the baseline source checksum before importing it.
