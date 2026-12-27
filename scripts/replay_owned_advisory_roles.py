"""Read-only paired replay of actual Role 01/07 on predeclared local inventory.

Run the same harness in separate source checkouts with the same manifest.
No truth labels, third-party queries, installation or runtime compromise claims.
The publisher range/explicit-list are model inputs, not independent effects.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.security_infra_data import analyze_exposure_posture, assess_threat_intelligence
from backend.supply_chain_intel import SoftwareComponent, TrustedAdvisoryRecord

_MAX_BYTES = 8 * 1024 * 1024
_MAX_CASES = 20_000


def replay(data: dict[str, Any], *, arm: str) -> list[dict[str, Any]]:
    cases = data.get("cases")
    if data.get("schema") != "opsblaze-role-advisory-v1" or not isinstance(cases, list) or len(cases) > _MAX_CASES:
        raise ValueError("invalid bounded advisory replay manifest")
    candidate = "pypi_ranges" in TrustedAdvisoryRecord.model_fields
    if candidate != (arm == "candidate"):
        raise ValueError("wrong source checkout for requested arm")
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in cases:
        case_id = row["case_id"]
        if not isinstance(case_id, str) or case_id in seen:
            raise ValueError("invalid or duplicate replay case id")
        seen.add(case_id)
        cutoff = datetime.fromisoformat(row["cutoff"])
        data_advisory = {**row["advisory"]}
        versions = data_advisory.pop("affected_versions")
        ranges = data_advisory.pop("pypi_ranges", [])
        if not isinstance(versions, list) or not isinstance(ranges, list):
            raise ValueError("invalid affected metadata")
        # The incumbent cannot represent ranges. Do not truncate or silently
        # reinterpret them. Explicit-only supplied metadata is the incumbent
        # representation, assessed separately from fully capable candidate rows.
        if len(versions) > 64 or len(ranges) > 64 or not (versions or (candidate and ranges)):
            results.append({"case_id": case_id, "role01": "unknown", "role07": "unknown",
                            "representation": "unsupported_input", "effect_authorized": False})
            continue
        data_advisory.update(affected_versions=tuple(versions),
                             published_at=datetime.fromisoformat(data_advisory["published_at"]))
        if candidate:
            data_advisory["pypi_ranges"] = tuple(ranges)
        try:
            advisory = TrustedAdvisoryRecord.model_validate(data_advisory)
            component = SoftwareComponent(tenant="advisory-replay", asset="locked-inventory",
                                          ecosystem="pypi", package=row["package"], version=row["version"],
                                          deployed_at=cutoff, artifact_sha256=row["artifact_sha256"])
        except ValueError:
            results.append({"case_id": case_id, "role01": "unknown", "role07": "unknown",
                            "representation": "rejected_input", "effect_authorized": False})
            continue
        common = dict(tenant=component.tenant, investigation_id="inv-advisory-replay",
                      components=[component], advisories=[advisory])
        threat, t_out = assess_threat_intelligence(until=cutoff, **common)
        exposure, e_out = analyze_exposure_posture(**common)
        if any(flag is not False for flag in (threat["effect_authorized"], exposure["effect_authorized"],
                                              t_out.effect_authorized, e_out.effect_authorized)):
            raise RuntimeError("advisory replay requires explicit read-only authority from both roles")
        threat_match = bool(threat["matched_threats"])
        exposure_match = any(f["category"] == "known_vulnerability_exposure" for f in exposure["findings"])
        # When a nonmatching explicit list accompanies unrepresentable ranges,
        # the incumbent's silence is not evidence that the package is safe.
        partial = not candidate and bool(ranges)
        result = {"case_id": case_id, "role01": "affected" if threat_match else "unknown" if (
                      partial or threat.get("unresolved_applicability") or t_out.execution_status == "abstained") else "not_affected",
                  "role07": "affected" if exposure_match else "unknown" if (
                      partial or exposure.get("unresolved_applicability") or e_out.execution_status == "abstained") else "not_affected",
                  "representation": "explicit_only_partial" if partial else "full",
                  "role01_match_count": len(threat["matched_threats"]),
                  "role07_match_count": sum(f["category"] == "known_vulnerability_exposure" for f in exposure["findings"]),
                  "effect_authorized": False}
        results.append(result)
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--arm", choices=("incumbent", "candidate"), required=True)
    args = parser.parse_args()
    if args.manifest.stat().st_size > _MAX_BYTES:
        raise ValueError("manifest exceeds byte limit")
    body = args.manifest.read_bytes()
    result = replay(json.loads(body), arm=args.arm)
    payload = {"schema": "opsblaze-role-advisory-predictions-v1", "arm": args.arm,
               "input_sha256": hashlib.sha256(body).hexdigest(), "predictions": result}
    with args.output.open("x") as stream:
        json.dump(payload, stream, sort_keys=True, separators=(",", ":"), allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
