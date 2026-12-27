# Frozen SMD normal-reference transfer comparison

**No test labels before both models' predictions and scores are fixed.**
This is a new diagnostic, not a rerun of the previous zero-shot NAB transfer
to machine-1-1, 2-1, 3-1. Use the next ordinal machine from each original SMD
group: machine-1-2, 2-2, 3-2. Source: [authors' repository](https://github.com/NetManAIOps/OmniAnomaly/tree/7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4/ServerMachineDataset).
Score every test row, never adjust predicted intervals using ground truth. Do
not use test labels or scores to select machines, configurations, or a winner.

Per machine, fit on the first floor(2n/3) of the publisher's train file,
calibrate on the untouched consecutive remainder, then infer once on its test
file. Inputs are the same 38 channels for both approaches. No test adaptation
or anomaly-label training. New environments without normal training histories
cannot use this comparison directly.

* Baseline: normal-reference median and IQR scales (floor at .02 fit range and
  1e-9), bounded absolute z levels. Per observation average the largest
  ceil(sqrt(d)) component magnitudes and take a causal EWMA alpha=.2.
* Candidate: same scaled levels clipped at ±8. Fit PCA on normal residuals,
  retaining 90% of fit variance (including ties). Compare current orthogonal
  residual with normal residual scale (IQR/1.349 floored at .25), clip at ±8.
  Combine single-step residual energy and sustained signed residual EWMA
  (alpha=.1, gain 2), using max of their top ceil(sqrt(d)) channel means.
  Apply the same final causal EWMA. No learned window keyed to events.
* Both separately use the higher 99th percentile of their calibration scores;
  strict greater-than for alert bits. EWMA is zero-initialized for each input
  segment. No separate paging rules. Calibration tail target is not a guarantee
  of test FPR under shift. Test counts, FPR, precision, recall, F1, AP, outside
  alert starts, new starts within episodes and latency in samples are evaluated
  independently from saved row-aligned outputs (not wall-time latency).
* Hypothesis: projecting away dominant normal co-movement reduces false pages
  from healthy bulk shifts, while retaining sustained off-manifold changes.
  Limits: anomalies along a normal component can disappear; unmodeled modes
  may increase false pages. Reject promotion with any material tradeoff or
  insufficient independent evidence. No production hooks or permissions.
* Research: Lakhina et al., [SIGCOMM 2004](https://conferences.sigcomm.org/sigcomm/2004/papers/p405-lakhina111.pdf)
  for the subspace construction; Fearnhead & Rigaill, [bounded outlier
  influence](https://arxiv.org/abs/1609.07363), informs the bounded-influence
  choice, not a claim to implement their estimator. [FOCuS](https://www.jmlr.org/papers/v24/21-1230.html)
  offers a more complex online mean-shift alternative; this small comparison
  uses a fixed directional EWMA instead. No third-party code or data bundled.
