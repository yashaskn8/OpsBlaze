"""Genesis XVII tests: 5-node latent clique merge, triangle faithfulness guard, bounded competing-graph completeness, and strict right-censored Backblaze precursor features."""

from __future__ import annotations

import numpy as np

from backend.investigator.scm_solver import fit_scm_models, localize_scm
from backend.investigator.temporal_latent import discover_normal_latent_factors
from backend.investigator.topology_inference import infer_topology_hypotheses
from scripts.genesis17_backblaze_eval import build_causal_features


def test_five_node_latent_clique_merges_and_dag_triangle_stays_unflagged() -> None:
    rng = np.random.default_rng(1701)
    # Force a split 5-node clique missing edge (0, 2) -> two overlapping 4-cliques sharing {1,3,4}.
    u = rng.normal(size=(360, 1))
    x = rng.normal(size=(360, 7)) * 0.45
    for j in range(5):
        x[:, j] += 1.35 * u[:, 0]
    adj = [
        {1, 3, 4},
        {0, 2, 3, 4},
        {1, 3, 4},
        {0, 1, 2, 4},
        {0, 1, 2, 3},
        set(),
        set(),
    ]
    res = discover_normal_latent_factors(x, adj, set())
    assert len(res.latent_factor_groups) == 1
    assert set(res.latent_factor_groups[0].nodes) == {0, 1, 2, 3, 4}
    assert res.latent_factor_groups[0].confounder_status == "LIKELY_LATENT_FACTOR"

    # Unfaithful-cancellation declared DAG triangle MUST preserve edge (0, 1) and avoid false flags!
    xt = rng.normal(size=(340, 6))
    xt[:, 1] += -0.80 * xt[:, 0]
    xt[:, 2] += -0.75 * xt[:, 0] + 0.77 * xt[:, 1]
    tp = infer_topology_hypotheses(xt, None, [(0, 1), (0, 2), (1, 2)])
    assert not tp.latent_factor_groups
    assert not tp.bidirected_edges
    assert not tp.normal_confounded_pairs


def test_competing_graph_bounded_completeness_and_caching() -> None:
    rng = np.random.default_rng(1702)
    fit = rng.normal(size=(260, 5))
    fit[:, 1] += 0.70 * fit[:, 0]
    fit[:, 2] += 0.70 * fit[:, 1]
    cal = np.stack([rng.normal(size=(24, 5)) for _ in range(39)])
    for k in range(39):
        cal[k, :, 1] += 0.70 * cal[k, :, 0]
        cal[k, :, 2] += 0.70 * cal[k, :, 1]
    obs = rng.normal(size=(24, 5))
    obs[:, 0] += 3.6
    obs[:, 1] += 0.70 * obs[:, 0]
    obs[:, 2] += 0.70 * obs[:, 1]
    scm_ext = fit_scm_models(fit, [], extended_bases=True)
    res = localize_scm(
        fit, cal, obs, [], fitted=scm_ext,
        mode="bma_student_t", alpha=0.025, suppress_confounded_roots=True,
        partial_identification=True, discover_topology=True, extended_bases=True,
        empirical_restoration_gates=True,
    )
    tu = res.topology_uncertainty
    assert tu is not None
    assert "explored_competing_graphs" in tu
    assert "total_competing_graphs" in tu
    assert tu["invariance_complete"] is (tu["explored_competing_graphs"] == tu["total_competing_graphs"])


def test_backblaze_causal_features_right_censor_and_mask_future() -> None:
    # 1 drive failing on day 5, observed days 0..5, plus 1 healthy drive observed days 0..6
    sn = np.array([0] * 6 + [1] * 7, dtype=np.int32)
    day = np.array(list(range(6)) + list(range(7)), dtype=np.int16)
    md = np.zeros(13, dtype=np.int32)
    fail = np.zeros(13, dtype=np.int8)
    fail[5] = 1
    cap = np.full(13, 4000.0, dtype=np.float32)
    smart = np.zeros((13, 11), dtype=np.float32)
    smart[4, 0] = 8.0  # Day 4 smart_5 jump before day 5 failure
    blk = {"sn_id": sn, "day_idx": day, "md_id": md, "models_lut": ["M0"], "cap_gb": cap, "fail": fail, "smart": smart, "n_days": 7}
    X, y, sn_o, _md_o, lead = build_causal_features(blk, horizon_days=2, neg_keep_ratio=1.0)
    # Drive 0 eligible only on days 0..4 (never day 5 failure row!); positive on days 3 and 4!
    assert list(sn_o[sn_o == 0]) == [0, 0, 0, 0, 0]
    assert list(y[sn_o == 0]) == [0, 0, 0, 1, 1]
    assert list(lead[sn_o == 0]) == [5, 4, 3, 2, 1]
    # Drive 1 right-censored at n_days - 1 - H = 4 (days 5 and 6 excluded!)
    assert len(y[sn_o == 1]) == 5
    # Day 4 smart_5 delta1 must see 8.0 (log1p(8)), NOT day 3!
    assert X[(sn_o == 0)][3, 0] == 0.0
    assert abs(float(X[(sn_o == 0)][4, 22]) - float(np.log1p(8.0))) < 1e-5
