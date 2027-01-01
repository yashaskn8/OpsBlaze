"""Declaration boundary for independently justified affine calibration models."""

from dataclasses import dataclass


from scripts.genesis26_affine_moment_bounds import AffineIdentification, identify


@dataclass(frozen=True)
class AffineCalibrationDeclaration:
    coefficient_ids: tuple[str, ...]
    nuisance_ids: tuple[str, ...]
    affine_map_reference: str
    moment_reference: str
    observation_references: tuple[str, ...]
    observation_costs: tuple[int, ...]
    correlation_model_justified: bool
    nuisance_domain_justified: bool
    sampling_and_omitted_effect_budget_included: bool
    scalar_observation_calibration_justified: bool


def scoped_identify(
    S,
    r,
    D,
    V,
    bounds,
    A=None,
    lower=None,
    upper=None,
    *,
    declaration=None,
    measurement_budget=0,
    margin=0.1,
):
    """Require the independently sourced declaration; never authenticate it.

    No actual acquisition or cost accounting is performed; references and
    costs describe already supplied observations. The result stays conditional
    even if the declaration is complete.
    """
    n = len(S)
    m = len(D)
    k = 0 if A is None else len(A)

    def reject(reason):
        return AffineIdentification(
            ((None, None),) * n, ("undetermined",) * n, reason, 0
        )

    if not isinstance(declaration, AffineCalibrationDeclaration):
        return reject("missing_affine_calibration_declaration")
    d = declaration

    def unique(items, count):
        return (
            isinstance(items, tuple)
            and len(items) == count
            and all(isinstance(x, str) and x.strip() for x in items)
            and len({x.strip() for x in items}) == count
        )

    if not (
        unique(d.coefficient_ids, n)
        and unique(d.nuisance_ids, m)
        and isinstance(d.affine_map_reference, str)
        and d.affine_map_reference.strip()
        and isinstance(d.moment_reference, str)
        and d.moment_reference.strip()
        and unique(d.observation_references, k)
        and isinstance(d.observation_costs, tuple)
        and len(d.observation_costs) == k
        and all(type(v) is int and v > 0 for v in d.observation_costs)
        and type(measurement_budget) is int
        and measurement_budget >= 0
        and sum(d.observation_costs) <= measurement_budget
        and d.correlation_model_justified is True
        and d.nuisance_domain_justified is True
        and d.sampling_and_omitted_effect_budget_included is True
        and (not k or d.scalar_observation_calibration_justified is True)
    ):
        return reject("unresolved_affine_calibration_declaration")
    if k and (lower is None or upper is None):
        return reject("missing_calibrated_scalar_observation_bounds")
    return identify(S, r, D, V, bounds, A, lower, upper, margin=margin)
