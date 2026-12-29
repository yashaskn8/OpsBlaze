import json
from itertools import combinations_with_replacement, product
from pathlib import Path

import pytest

from scripts.genesis3_collective import bounds, study


def test_exact_against_all_two_bit_tables_and_decoders():
    # Four windows. Each bit fires once in each class. Two disagreements
    # could fall entirely on the normals or entirely on the incidents.
    patterns = list(product((0, 1), repeat=2))
    tables = list(combinations_with_replacement(patterns, 2))
    possibilities = []
    for pos, neg in product(tables, repeat=2):
        if any(
            sum(row[i] for row in block) != 1 for block in (pos, neg) for i in range(2)
        ):
            continue
        if sum(a != b for a, b in pos + neg) == 2:
            possibilities.append((pos, neg))
    actual = bounds(2, [(1, 1), (1, 1)], [(0, 1, 2)])
    assert actual["shared_misses"] == [0, 1]
    assert actual["shared_nonreferrals_on_normals"] == [0, 1]
    for cap, upper in enumerate(actual["tp_ceiling_by_fp_cap"]):
        outcomes = []
        for pos, neg in possibilities:
            for decoder in product((0, 1), repeat=4):
                accepted = {p for p, bit in zip(patterns, decoder, strict=True) if bit}
                if sum(row in accepted for row in neg) <= cap:
                    outcomes.append(sum(row in accepted for row in pos))
        assert upper == max(outcomes)


def test_copies_add_no_information_and_complementary_evidence_can_help():
    alone = bounds(4, [(2, 1)], [])
    copies = bounds(4, [(2, 1)] * 3, [(0, 1, 0), (0, 2, 0)])
    assert copies == alone
    assert alone["tp_ceiling_by_fp_cap"] == [0, 2, 2, 2, 4]
    assert bounds(4, [(2, 0)] * 2, [(0, 1, 4)])["tp_ceiling_by_fp_cap"][0] == 4


def test_inconsistent_or_unbounded_evidence_rejected():
    with pytest.raises(ValueError, match="infeasible"):
        bounds(4, [(2, 1)] * 2, [(0, 1, 1)])
    with pytest.raises(ValueError):
        bounds(4, [(1, 0)] * 9, [])


def test_report_keeps_prior_decisions_and_exposes_lost_information():
    report = study()
    receipt = Path("docs/engineering/titan_genesis_iii/collective_results.json")
    recorded = json.loads(receipt.read_bytes())
    recorded.pop("cost")
    assert report == recorded
    assert report["promotion_eligible"] is False
    assert report["real_world_effect_authorized"] is False
    assert report["round1"]["fused_bits"]["tp_ceiling_by_fp_cap"][:4] == [7] * 4
    semantic = report["round2"]["fused_bits"]
    assert semantic["shared_misses"] == [9, 9]
    assert semantic["shared_nonreferrals_on_normals"] == [9, 9]
    assert semantic["tp_ceiling_by_fp_cap"][:9] == [3] * 9
    assert semantic["tp_ceiling_by_fp_cap"][9] == 12
    prior = report["round2"]["comparators"]["previous:card:dependence"]
    expanded = report["round2"]["with_individual_producer_bits"]
    assert expanded["tp_ceiling_by_fp_cap"][prior["fp"]] == 5 < prior["tp"]
