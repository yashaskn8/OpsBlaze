"""Genesis XII fresh frozen evaluation xii2 (Jeffreys BF>=3*k SCM gate + contingent DP split)."""

from __future__ import annotations

import hashlib
import json
import random
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from backend.investigator import causal_engine as ce
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord
from scripts.genesis12_eval_suite import NOW, _rec, run_scm_xii

CACHE = Path(".venv/g12")
ROOT = Path("docs/engineering/genesis_xii")


def _load_seeds_xii2() -> dict[str, str]:
    seeds = json.loads((CACHE / "seeds_xii2.json").read_text(encoding="utf-8"))
    design = json.loads((ROOT / "design.json").read_text(encoding="utf-8"))
    for k, exp in design["seed_commitments_xii2_sha256"].items():
        if hashlib.sha256(seeds[k].encode("utf-8")).hexdigest() != exp:
            raise ValueError(f"xii2 seed mismatch: {k}")
    return seeds


def run_adaptive_het_xii2(seed_hex: str) -> dict[str, Any]:
    rng = random.Random(int(seed_hex, 16))
    H: EvidenceSourceKind = "service_health"
    D: EvidenceSourceKind = "service_dependencies"
    P: EvidenceSourceKind = "postgresql_observation"
    Q: EvidenceSourceKind = "resource_queue_metrics"
    C: EvidenceSourceKind = "deployment_config_change"
    L: EvidenceSourceKind = "application_logs"
    custom_costs: dict[EvidenceSourceKind, int] = {H: 1, D: 1, C: 1, Q: 2, L: 2, P: 4}
    cases = []
    for _ in range(40):
        gw, s1, s2, s3, db, ok = [f"q-{rng.randint(1000, 9999)}-{j}" for j in range(6)]
        for label, faults, abst in (
            ("dual_cfg_queue", [(s1, "configuration_mismatch", C, {"config_mismatch": True}), (s2, "resource_pressure", Q, {"saturated": True})], False),
            ("dual_db_dns", [(db, "database_contention", P, {"reachable": True, "ungranted_locks": 7}), (s3, "dns_failure", L, {"total_lines": 100, "error_count": 20, "error_ratio": 0.2, "error_categories": {"dns_servfail": 20}})], False),
            ("dual_db_cfg", [(db, "database_contention", P, {"reachable": True, "ungranted_locks": 5}), (s1, "configuration_mismatch", C, {"config_mismatch": True})], False),
            ("healthy_null", [], False),
            ("unobs_shared", [], True),
        ):
            menu: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]] = {k: [] for k in (H, D, P, Q, C, L)}
            truth: set[tuple[str, str]] = set()
            all_hinted = True
            if label == "unobs_shared":
                menu[H].extend([_rec(H, s1, healthy=False, status_code=503), _rec(H, s2, healthy=False, status_code=503), _rec(H, db, availability="UNAVAILABLE")])
                menu[D].append(_rec(D, gw, edges=[[s1, db], [s2, db]]))
            elif not faults:
                for s in (gw, s1, s2, ok):
                    menu[H].append(_rec(H, s, healthy=True, status_code=200))
                menu[D].append(_rec(D, gw, edges=[[gw, s1], [gw, s2]]))
            else:
                menu[H].append(_rec(H, gw, healthy=False, status_code=502))
                for svc, fc, kind, pl in faults:
                    hint = {"error": "config mismatch"} if fc == "configuration_mismatch" else ({"error": "queue overload"} if fc == "resource_pressure" else ({"database": "contended"} if fc == "database_contention" else {"error": "dns servfail"}))
                    show_hint = rng.random() > 0.35
                    if not show_hint:
                        all_hinted = False
                    menu[H].append(_rec(H, svc, healthy=False, status_code=503, body_fields=hint if show_hint else {}))
                    menu[kind].append(_rec(kind, svc, **pl))
                    truth.add((svc, fc))
                menu[D].append(_rec(D, gw, edges=[[gw, s1], [gw, s2], [gw, s3], [s1, db]]))
            for k, pl in ((P, {"reachable": True, "contended": False}), (Q, {"saturated": False}), (C, {"config_mismatch": False}), (L, {"total_lines": 100, "error_count": 0, "error_ratio": 0.0, "error_categories": {}})):
                if not menu[k]:
                    menu[k].append(_rec(k, ok, **pl))
            cases.append({"label": label, "menu": menu, "truth": truth, "expect_abst": abst, "all_hinted": all_hinted})

    out = {}
    for pol, max_c in (("g12_contingent_dp_c9", 9), ("static_cheap_c9", 9), ("exhaustive_oracle_c11", 11)):
        safe = n = fc = tot_cost = h_ok = h_n = u_ok = u_n = 0
        certs: dict[str, int] = defaultdict(int)
        for c in cases:
            menu = c["menu"]
            if pol == "exhaustive_oracle_c11":
                used = sorted(menu)
                rep = ce.analyze_operational_evidence([r for k in used for r in menu[k]], now=NOW, detect_latent_confounders=True)
                cost = sum(custom_costs[k] for k in used)
            elif pol == "static_cheap_c9":
                used = []
                cost = 0
                recs = []
                for k in (H, D, C, Q, L, P):
                    if cost + custom_costs[k] <= max_c:
                        used.append(k)
                        cost += custom_costs[k]
                        recs.extend(menu[k])
                rep = ce.analyze_operational_evidence(recs, now=NOW, detect_latent_confounders=True)
            else:
                res = ce.run_bayesian_investigation(available_probes=menu, max_probes=6, max_cost_units=max_c, now=NOW, probe_costs=custom_costs)
                rep = res["report"]
                cost = sum(custom_costs[k] for k in res["probed_kinds"])
                assert cost <= max_c
                certs[res["stopping_certificate"]["certificate_kind"]] += 1
            pred = {(r["service"], r["fault_class"]) for r in rep.root_causes}
            ok = (rep.decision == "ABSTAIN") if c["expect_abst"] else (rep.decision != "ABSTAIN" and pred == c["truth"])
            n += 1
            safe += int(ok)
            tot_cost += cost
            fc += int(bool(pred)) if (c["expect_abst"] or not c["truth"]) else 0
            if c["all_hinted"]:
                h_n += 1
                h_ok += int(ok)
            else:
                u_n += 1
                u_ok += int(ok)
        out[pol] = {
            "safe": f"{safe}/{n}",
            "safe_rate": round(safe / n, 4),
            "hint_identifiable": f"{h_ok}/{h_n}",
            "partial_or_no_hint": f"{u_ok}/{u_n}",
            "false_certs": fc,
            "mean_cost_custom": round(tot_cost / n, 3),
            "stopping_certificates": dict(sorted(certs.items())),
        }
    return {"custom_probe_costs": custom_costs, "budget_cap": 9, "n_cases": len(cases), "policies": out}


def main() -> None:
    t0 = time.perf_counter()
    seeds = _load_seeds_xii2()
    res: dict[str, Any] = {
        "protocol": "opsblaze-genesis-xii-fresh-xii2",
        "scm_mech_xii2": run_scm_xii(seeds["mech_xii2"], mode_kind="mech_xii1"),
        "scm_stress_xii2": run_scm_xii(seeds["stress_xii2"], mode_kind="stress_xii1"),
        "scm_disjoint_xii2": run_scm_xii(seeds["disjoint_scm_xii2"], mode_kind="disjoint_scm_xii1"),
        "adaptive_het_xii2": run_adaptive_het_xii2(seeds["adaptive_het_xii2"]),
    }
    res["wall_seconds"] = round(time.perf_counter() - t0, 2)
    (CACHE / "suite_results_xii2.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for k in ("scm_mech_xii2", "scm_stress_xii2", "scm_disjoint_xii2"):
        print(f"=== {k} ===", flush=True)
        for m, blk in res[k]["summary"].items():
            o = blk["overall"]
            print(f"  {m:20s} exact={o['exact']:4d}/{o['n']} ({o['exact_rate']:.4f}) P={o['precision']} R={o['recall']} F1={o['f1']} cov={o['coverage']} fnull={o['false_null']}/{o['null_n']} lat={o['latent_hits']}/{o['latent_n']} lcf={o['latent_cert_fp']}", flush=True)
    print("=== adaptive_het_xii2 ===", json.dumps(res["adaptive_het_xii2"]["policies"]), flush=True)


if __name__ == "__main__":
    main()
