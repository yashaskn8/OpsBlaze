# Prospective temporal residual study — SMD, ninth machine cohort

Source is [OmniAnomaly's published ServerMachineDataset](https://github.com/NetManAIOps/OmniAnomaly/tree/7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4/ServerMachineDataset).
All prior machine-*-1 and machine-*-2 cohorts are exposed and excluded.
Fixed development machines: 1-3, 2-3, 3-3. Fixed held machines: 1-4, 2-4,
3-4, 1-5, 2-5, 3-5. W6 alone accesses any test labels after predictions
are hash-pinned. No configuration or selection uses development/held truth.
Train independently per machine, per the publisher's normal training regime.
This is transfer across unseen machines given local normal history, not
cold-start generalization; three infrastructure groups are represented in
both splits, not separate enterprises. No artificial data for performance.

Compare exact previous robust marginal score (median/IQR floor, largest
ceil(sqrt(d)) absolute clipped standardized channels, EWMA .2) using its
existing NormalSubspace.fit(...).scores(...)[...,0] on the first two thirds
of training file, with its historical threshold (strictly greater than the
higher-method 99th percentile of the remaining normal training scores).

New candidate's sole configuration:
* Split same first two thirds into first 3/4 available for robust transform
  and predictor fit, remaining 1/4 for reference ranks. Last third still
  reserved for operating-point calibration, independently of all test rows.
* Fit median/IQR scale floored by 2% fit range and 1e-9. Transform asinh,
  bounded at ±20 to retain monotone tails instead of flooring all outliers at
  the same ±8 magnitude. Forecast each transformed channel with a single
  joint ridge regression from previous row and two previous EW states
  (alphas 1/8, 1/32). Never use current observation in its predictors.
  Huber-style multivariate IRLS (three fixed refits; row weight min(1,
  1.5 / RMS standardized forecast error), scales normal MAD floor .05,
  ridge penalty .05 per feature). Constant and rank-deficient channels safe.
* Each channel keeps up to 2048 sorted normal reference observations of
  absolute median-level deviation and absolute forecast residual deviation,
  selected by equally spaced chronological indices, not largest values.
  Score each magnitude using the **inclusive** upper-tail empirical rank
  (larger or equal counts plus one)/(n+1); -log tail rank yields common
  evidence units and ties never interpreted as unseen excess.
* Per sample combine top ceil(sqrt(d)) mean with maximum, equal weights,
  across the two evidence families: magnitude departure and dependency-
  conditioned residual. Take max of the two per-family aggregates.
  This preserves evidence along a dominant normal component instead of
  projecting all of it away. The same final EWMA .2 as the incumbent
  supplies limited persistence. No separate slow positive feedback, no
  hidden hysteresis, no posterior adaptation on test. Initial EW states are
  zero, first residual unscored (level still eligible). All rows remain in
  population. Reject nonfinite/malformed matrices, bounded scratch and fits.
* Same strict 99th percentile cut on each arm's last-third normal
  calibration scores. Threshold target is nominal empirical occupancy
  only, not a finite-time guarantee under autocorrelation or drift.

Hypothesis: the old PCA variant removed failure evidence aligned with
ordinary components and its 2× slow absolute response increased alert dwell.
Independent frozen prior results support only the empirical dwell increase,
not its causal attribution (mean 4.61→25.82 samples). A lagged residual
measures dependence in time; inclusive ranks reduce noisy high-range channel
dominance; retaining level surprise avoids suppressing slow drifts.
Risks: legitimate operating modes, fit contamination, sudden unseen regimes,
small empirical tails and predictable anomalies can still cause errors.
No promotion on an F1-only tradeoff; all results, including negatives, kept.

Research: [Su et al., KDD 2019](https://github.com/NetManAIOps/OmniAnomaly)
models temporal dependencies; [TranAD, PVLDB 2022](https://arxiv.org/abs/2201.07284)
compares sequence-conditioned reconstruction; [Kim et al., 2022](https://arxiv.org/abs/2109.05257)
warns that point adjustment overstates F1. This deliberately small inspectable
robust forecast/tail comparator is not a reimplementation of these networks.
No external code or dataset redistributed.

W6 reports per machine and pooled confusions, precision/recall/F1/FPR,
mean machine AP/AUROC, uncovered episodes, starts outside truth, new
within-event starts and detected latency in samples. Machine-clustered
paired uncertainty acknowledges finite cohort. CPU/RSS, prediction seals and
tests recorded. All code and source labels remain offline; production auth,
calibration, deployment and response policies untouched.
