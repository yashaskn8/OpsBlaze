import numpy as np

from scripts.genesis20_temporal_paired import paired_evidence


def _data():
    rng = np.random.default_rng(14771)
    raw = rng.normal(size=(720, 5))
    raw[2:, 1] += 1.1 * raw[:-2, 0]
    raw[4:, 2] -= 0.95 * raw[:-4, 1]
    raw[1:, 3] += 1.15 * raw[:-1, 2]
    return raw


def _export(raw, filters):
    x = raw.copy()
    for j, phi in filters.items():
        for t in range(1, len(raw)):
            x[t, j] = phi * x[t - 1, j] + (1 - phi) * raw[t, j]
    return x


def test_separate_raw_measurements_resolve_two_export_filters():
    raw = _data()
    x = _export(raw, {1: 0.41, 2: 0.72})
    refs = x.copy()
    r = paired_evidence(x, raw[:, [1, 2]], (1, 2), evidence_verified=True)
    assert r.state == "verified_transfer_profile_only"
    np.testing.assert_allclose([t.pole for t in r.transfers], [0.41, 0.72], atol=1.0e-7)
    assert r.edge_lags == {(0, 1, 2), (1, 2, 4), (2, 3, 1)}
    np.testing.assert_array_equal(x, refs)


def test_malformed_or_unattested_measurement_cannot_supply_graph_evidence():
    raw = _data()
    x = _export(raw, {1: 0.58})
    base = paired_evidence(x, raw[:, 1], 1)
    assert base.state == "outside_scope"
    for v in (raw[::-1, 1], np.roll(raw[:, 1], 1), raw[:, 1] * -1, raw[:, 1] + 0.2):
        bad = paired_evidence(x, v, 1, evidence_verified=True)
        assert bad.state == "ambiguous_no_admissible_profile"
        assert bad.edge_lags == base.edge_lags
        assert not bad.transfers


def test_duplicate_off_grid_and_wrong_clock_rejected():
    raw = _data()
    x = _export(raw, {1: 0.52})
    t = np.arange(len(raw), dtype=float)
    duplicate = t.copy()
    duplicate[30] = duplicate[29]
    assert (
        paired_evidence(
            x, raw[:, 1], 1, timestamps=duplicate, evidence_verified=True
        ).state
        == "outside_scope"
    )
    assert (
        paired_evidence(
            x, raw[:, 1], 1, raw_timestamps=duplicate, evidence_verified=True
        ).state
        == "ambiguous_no_admissible_profile"
    )
    assert (
        paired_evidence(
            x, raw[:, 1], 1, raw_timestamps=t + 0.5, evidence_verified=True
        ).state
        == "ambiguous_no_admissible_profile"
    )
    # A one-tick shift is on-grid but conflicts with the recorded recurrence.
    assert (
        paired_evidence(
            x, raw[:, 1], 1, raw_timestamps=t + 1, evidence_verified=True
        ).state
        == "ambiguous_no_admissible_profile"
    )


def test_nonstationarity_and_value_correlated_dropout_are_not_laundered():
    raw = _data()
    x = raw.copy()
    for t in range(1, len(raw)):
        phi = 0.52 if t < len(raw) // 2 else 0.15
        x[t, 1] = phi * x[t - 1, 1] + (1 - phi) * raw[t, 1]
    assert (
        paired_evidence(x, raw[:, 1], 1, evidence_verified=True).state
        == "ambiguous_no_admissible_profile"
    )
    x = _export(raw, {1: 0.52})
    scarce = raw[:, 1].copy()
    scarce[len(scarce) // 2 :] = np.nan
    assert (
        paired_evidence(x, scarce, 1, evidence_verified=True).state
        == "ambiguous_no_admissible_profile"
    )
    censored = raw[:, 1].copy()
    censored[censored < 0.35] = np.nan
    # Missingness is informative; no claim that the original graph is exact
    # or dropout has become independent when the observed profile fits.
    r = paired_evidence(x, censored, 1, evidence_verified=True)
    assert r.state in (
        "ambiguous_no_admissible_profile",
        "verified_transfer_profile_only",
    )
    if r.transfers:
        assert r.transfers[0].used_raw_observations == np.isfinite(censored).sum()


def test_true_physical_memory_is_not_a_filter():
    raw = _data()
    for t in range(1, len(raw)):
        raw[t, 1] += 0.56 * raw[t - 1, 1]
    r = paired_evidence(raw, raw[:, 1], 1, evidence_verified=True)
    assert r.transfers[0].pole == 0.0
    wrong = raw.copy()
    outside = paired_evidence(wrong, np.ones(len(raw)), 1, evidence_verified=True)
    assert outside.state == "ambiguous_no_admissible_profile"


def test_cascade_and_contradictory_channel_pair_decline_atomically():
    raw = _data()
    x = _export(_export(raw, {1: 0.5}), {1: 0.3, 2: 0.7})
    r = paired_evidence(x, raw[:, [1, 2]], (1, 2), evidence_verified=True)
    assert r.state == "ambiguous_no_admissible_profile"
    assert not r.transfers


def test_provenance_assertion_cannot_be_authenticated_by_transfer_fit():
    x = _data()
    forged = x[:, 1].copy()
    forged[1:] = (x[1:, 1] - 0.61 * x[:-1, 1]) / 0.39
    assert paired_evidence(x, forged, 1).state == "outside_scope"
    # An algebraic forgery fits by construction. The caller's independent
    # telemetry attestation is essential; fitting is not authentication.
    result = paired_evidence(x, forged, 1, evidence_verified=True)
    assert result.state == "verified_transfer_profile_only"
    assert abs(result.transfers[0].pole - 0.61) < 1.0e-7
    assert result.reason == "observed_recurrence_only_not_causal"


def test_unobserved_nonstationarity_is_not_disproven_by_observed_pairs():
    raw = _data()
    x = raw.copy()
    # Pole changes only in a missing raw interval. Remaining matched windows
    # cannot falsify it; report observed support rather than complete scope.
    slip = np.zeros(len(raw), dtype=bool)
    slip[290:350] = True
    for t in range(1, len(raw)):
        phi = 0.15 if slip[t] else 0.68
        x[t, 1] = phi * x[t - 1, 1] + (1 - phi) * raw[t, 1]
    observed = raw[:, 1].copy()
    observed[slip] = np.nan
    result = paired_evidence(x, observed, 1, evidence_verified=True)
    assert result.state == "verified_transfer_profile_only"
    assert result.transfers[0].used_raw_observations == len(raw) - int(slip.sum())
    assert sum(result.transfers[0].observed_pairs) == len(raw) - int(slip.sum()) - 1
