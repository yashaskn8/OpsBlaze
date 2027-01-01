import numpy as np
from scripts.genesis20_temporal_hierarchy import hierarchical_hypotheses, prepare_paired


def _case(seed=5871):
    rng = np.random.default_rng(seed)
    n, d = 920, 6
    raw = np.zeros((n, d))
    eta = rng.normal(size=(n, d))
    for t in range(1, n):
        eta[t, 1:4] += [0.44, -0.35, 0.28] * eta[t - 1, 1:4]
    for t in range(4, n):
        raw[t] = eta[t]
        raw[t, 1] += 0.36 * raw[t - 1, 1] + 0.82 * raw[t - 2, 0]
        raw[t, 2] += 0.48 * raw[t - 1, 2] - 0.96 * raw[t - 3, 1]
        raw[t, 3] += 0.65 * raw[t - 1, 2] - 0.42 * raw[t - 2, 2]
    x = raw.copy()
    poles = (0.45, 0.67)
    for j, p in zip((1, 2), poles, strict=True):
        for t in range(1, n):
            x[t, j] = p * x[t - 1, j] + (1 - p) * raw[t, j]
    paired = raw[:, [1, 2]].copy()
    paired[::8, 0] = np.nan
    paired[2::9, 1] = np.nan
    return x, raw, paired, poles


def test_joint_multiple_calibrated_inverse_recovers_only_existing_clock_pairs():
    x, raw, paired, poles = _case()
    keep = np.arange(len(x)) % 19 != 3
    # An exported counter is additionally unavailable at ordinary retained times.
    x[::23, 1] = np.nan
    x[::29, 2] = np.nan
    before = x.copy()
    result = prepare_paired(
        x[keep],
        paired[keep],
        (1, 2),
        timestamps=np.flatnonzero(keep),
        raw_timestamps=np.flatnonzero(keep),
        evidence_verified=True,
        declared_poles=poles,
        recurrence_verified=True,
    )
    assert result.state == "conditional_export_inverse"
    for i, j in enumerate((1, 2)):
        present = np.isfinite(paired[keep, i])
        derived = np.isfinite(result.values[:, j]) & ~present
        assert derived.sum() == result.derived_counts[i]
        observed = np.isfinite(result.values[:, j])
        np.testing.assert_allclose(
            result.values[observed, j], raw[keep][observed, j], rtol=1e-9, atol=1e-9
        )
        assert np.any(~observed)
        assert result.measured_counts[i] == present.sum()
    np.testing.assert_array_equal(x, before)


def test_declared_recurrence_is_independent_and_atomic():
    x, _, paired, poles = _case()
    a = prepare_paired(x, paired, (1, 2), evidence_verified=True, declared_poles=poles)
    assert a.state == "calibrated_raw_only"
    b = prepare_paired(
        x,
        paired,
        (1, 2),
        evidence_verified=True,
        declared_poles=(poles[0], 0.01),
        recurrence_verified=True,
    )
    assert b.state == "calibrated_raw_only"
    assert a.derived_counts == b.derived_counts == (0, 0)
    np.testing.assert_array_equal(a.values, b.values)
    np.testing.assert_array_equal(a.values[:, [1, 2]], paired)
    c = prepare_paired(
        x,
        paired,
        (1, 2),
        evidence_verified=True,
        declared_poles=(0.99, poles[1]),
        recurrence_verified=True,
    )
    assert c.state == "calibrated_raw_only"
    assert c.derived_counts == (0, 0)


def test_unattested_evidence_and_duplicate_clocks_cannot_derive():
    x, _, paired, poles = _case()
    a = hierarchical_hypotheses(
        x, paired, (1, 2), declared_poles=poles, recurrence_verified=True
    )
    b = hierarchical_hypotheses(x)
    assert a.state == b.state == "observed_only"
    assert a.edge_lags == b.edge_lags
    assert not a.derived_counts
    t = np.arange(len(x), dtype=float)
    t[10] = t[9]
    c = hierarchical_hypotheses(
        x,
        paired,
        (1, 2),
        timestamps=t,
        evidence_verified=True,
        declared_poles=poles,
        recurrence_verified=True,
    )
    assert c.state == "observed_only" and not c.derived_counts and not c.edge_lags


def test_false_recurrence_attestation_during_mask_is_not_authenticatable():
    x, raw, paired, poles = _case()
    # Replace one exporter only while its raw counter is missing. Algebraic
    # fit on observed pairs has no power to disprove that unseen change.
    mask = np.zeros(len(x), dtype=bool)
    mask[330:370] = True
    paired[mask, 0] = np.nan
    for t in range(1, len(x)):
        p = 0.18 if mask[t] else poles[0]
        x[t, 1] = p * x[t - 1, 1] + (1 - p) * raw[t, 1]
    assert (
        prepare_paired(x, paired, (1, 2), evidence_verified=True).state
        == "calibrated_raw_only"
    )
    # A dishonest external full-scope attestation may create wrong conditional
    # derivations. Preserve this boundary as an explicit impossibility test.
    result = prepare_paired(
        x,
        paired,
        (1, 2),
        evidence_verified=True,
        declared_poles=poles,
        recurrence_verified=True,
    )
    assert result.state == "conditional_export_inverse"
    assert np.max(np.abs(result.values[mask, 1] - raw[mask, 1])) > 0.1
    assert result.derived_counts[0] > 0


def test_hierarchy_keeps_calibration_and_graph_hypothesis_separate():
    x, _, paired, poles = _case()
    r = hierarchical_hypotheses(
        x,
        paired,
        (1, 2),
        evidence_verified=True,
        declared_poles=poles,
        recurrence_verified=True,
    )
    assert r.state == "conditional_export_inverse"
    assert r.derived_counts[0] > 0 and r.derived_counts[1] > 0
    assert r.paired_channels == (1, 2)
    assert r.competing_edge_lags
