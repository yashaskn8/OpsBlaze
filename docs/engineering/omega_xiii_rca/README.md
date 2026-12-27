# Reproducing the OMEGA XIII causal ranking checks

These are research entry points, not a replacement for the serving engine. The experiment ranks an observed component **after being given the incident start**. It does not test incident detection, recover unobserved causes, or prove that a proposed fix would resolve the incident.

## Inputs and commands

Use a local copy of the [OpenRCA research telemetry](https://github.com/microsoft/OpenRCA). No network or external inference is required by the ranking commands. Arrange the original CSVs as `DATA/Bank/record.csv`, `DATA/Telecom/record.csv`, and `DATA/<System>_<YYYY_MM_DD>/<filename>.csv`. The source receipts in the repository identify the exact bytes and populations. Do not publish raw telemetry or assume a commercial data license.

```sh
python scripts/replay_omega_xiii_causal.py --data-dir DATA --scope metrics --out metrics.json
python scripts/replay_omega_xiii_causal.py --data-dir DATA --scope full --out full.json
python scripts/report_omega_xiii_causal.py --snapshot metrics.json --snapshot full.json
python scripts/report_omega_xiii_causal.py    # re-score saved predictions, not raw data
python scripts/forward_omega_xiii_causal.py --data-dir DATA --out forward.json
python -m pytest -q tests/test_omega_xiii_causal.py tests/test_omega_ix_causal_engine.py
```

The full replay follows the historical contract: Bank container metrics, service logs and spans; Telecom's four metric tables and spans. The Bank log and both trace pre/post windows are capped by the original extractor. The metric-only experiment uses only metric-observed entities and never substitutes for the full run. Both use 15 pre-incident minutes, 10 post-incident minutes and 60-second metric bins. Where bins are missing, early retained samples do not establish exact minute-level onset. The capacity challenger requires complete windows and typed measurements.

For the published RCAEval BARO comparator, place the exact two Python files and LICENSE from the revision in `rcaeval_baro_source.json` in their original relative locations. With pandas, NumPy and scikit-learn installed, run:

```sh
python scripts/official_omega_xiii_baro.py --data-dir DATA --upstream-source RCAEval --out published-baro.json
```

This explicitly executes the pinned upstream **metric ranking function** using the known injection split. It is not an execution of the paper's unknown-onset detection task. Its metric-to-entity aggregation is local and documented separately from the local `baro_style` approximation.

## Interpreting the proof

* **Forced** Top1, Top3 and MRR score the complete ordering, including incidents where the system would abstain.
* **Actionable** Top1, Top3 and MRR score abstentions as misses over **all** incidents. `accuracy_among_answered` has a different denominator; compare coverage too.
* The unconstrained v7 objective learns only from numeric per-entity evidence and a frozen incumbent rank. Date-crossfit excludes the held incident date, but its training may include later dates. It is not a chronological deployment test.
* The guarded shortlist allows only an evidence-supported reordering of the incumbent's three candidates. It cannot add an entity, change shortlist coverage, or increase the number of answered incidents.
* The preregistered later-date check in `later_public_date_protocol.json` selects all incidents on each system's first later date and forbids training windows that overlap or occur after the first held observation. Public, same-benchmark data are still not protected or externally adjudicated validation.
* Raw margins and heuristic confidence scores are not probabilities. Where no confidence estimate exists, the report does not claim zero confidently wrong answers.
* See the [generated evidence](../TITAN_OMEGA_XIII_CAUSAL_INTELLIGENCE.json) for measured populations, source digests, case-level gains/losses, and acceptance limits. Preserve the incumbent unless a separately authorized release meets its existing criteria.
