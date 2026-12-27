# Hourly forecast transfer: quality, coverage and runtime cost are different

The challenger is **research only and rejected**, not registered with serving. See the full `OMEGA_XV_PRSA_PAIRED_FORECAST_RESULTS.json`. The experiment compares fixed W4 model code (revision and exact three file digests in `prsa-pins.json`), the exact published incumbent, and last-observed persistence. Forecast replay only requires the original read-only experimental files `backend/evaluation/causal_forecast_mixture.py`, `scripts/qualify_omega_xiv_prsa_forecast.py` and the baseline module `backend/security_forecasting.py` in a checkout of the project. Match all three digests before claiming an exact reproduction.

Publisher: [Song Chen, Beijing Multi-Site Air Quality, UCI 501](https://doi.org/10.24432/C5RK5G), CC BY 4.0. Download the unmodified UCI archive to your own computer. Do not distribute the original observations with this receipt. `$ARCHIVE` is its absolute path; `$OUT` is a new empty directory. Scripts are invoked from the project root in a Python 3.12 environment with the repository's locked NumPy dependency. Six stations for 2015 development, six different stations in 2016 for the held assessment, 26 non-overlapping weekly origins per station, all 11 numeric channels, horizons 1/3/6 actual hours, native/gap/cold18 histories of the same targets. All selected rows, including missing target observations, remain accounted for. The independent projector checks input and target times cannot overlap anywhere across the 26 held origins.

```sh
python -m scripts.project_prsa_evaluation "$ARCHIVE" "$OUT/history.jsonl" history
python -m scripts.qualify_omega_xiv_prsa_forecast --history "$OUT/history.jsonl" \
  --sha256 0187926d4037d6f872fd40afdcd0319fdb09d7dd6d3ffdda56371d9026c28efb \
  --split held --output "$OUT/predictions.jsonl"
python -m scripts.qualify_prsa_semantic_pin "$OUT/predictions.jsonl" \
  28e7ceffdc47fdbfdf806ea6c251284bd8f17417d4a15e882552b77369a6e160 > "$OUT/prediction-seal.json"
PIN=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["raw_sha256"])' "$OUT/prediction-seal.json")
python -m scripts.project_prsa_evaluation "$ARCHIVE" "$OUT/truth.jsonl" truth \
  --predictions "$OUT/predictions.jsonl" --pin "$PIN"
python -m scripts.score_prsa_matched_forecasts "$OUT/history.jsonl" "$OUT/predictions.jsonl" \
  "$OUT/truth.jsonl" "$PIN" > "$OUT/aggregate.json"
```

The original raw file is pinned separately from its deterministic semantic digest: timing fields vary from run to run. The semantic digest covers every prediction key and value except the two measured CPU times, using ordinal compact sorted-key UTF-8 JSON and one newline per record. Compare performance aggregates independently of this timing metadata and raw prediction hash. The optional development projector `prepare_prsa_dev` writes only the chosen development stations. The candidate's additional cold18 forecasts were evaluated against persistence on the **intersection** of their observed, scaled support. Bootstrap sensitivity for the native and gap comparisons resamples all correlated point/interval outcomes together using whole sites, site-stratified weeks, or shared calendar weeks. None establishes production performance.
