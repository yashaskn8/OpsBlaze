"""Require an explicit independently sourced uncertainty-budget declaration.

A reviewer-supplied budget is unverified. Moment bounds are useful only
conditional on its actual correctness. This wrapper cannot validate sensor
independence or external calibration provenance.
"""

from dataclasses import dataclass

import numpy as np

from scripts.genesis21_moment_bounds import CoefficientBounds, identify


@dataclass(frozen=True)
class CalibratedMomentDeclaration:
    coefficient_ids: tuple[str, ...]
    calibration_reference: str
    moment_provenance_reference: str
    sampling_uncertainty_included: bool
    sensor_calibration_and_correlated_error_included: bool
    residual_model_and_omitted_cause_budget_included: bool
    model_scope_and_lag_basis_agreed: bool


@dataclass(frozen=True)
class EvidenceRequirement:
    coefficient: str
    current_status: str
    demonstrably_sufficient_common_multiplier: float | None
    status_at_proposed_reduction: str | None
    meaning: str = "prospective sensitivity at fixed moment center; not an observed calibration improvement"
    certified: bool = False


def _valid_declaration(declaration, n):
    return (
        isinstance(declaration, CalibratedMomentDeclaration)
        and isinstance(declaration.coefficient_ids, tuple)
        and len(declaration.coefficient_ids) == n
        and all(isinstance(v, str) and v.strip() for v in declaration.coefficient_ids)
        and len({v.strip() for v in declaration.coefficient_ids}) == n
        and isinstance(declaration.calibration_reference, str)
        and declaration.calibration_reference.strip()
        and isinstance(declaration.moment_provenance_reference, str)
        and declaration.moment_provenance_reference.strip()
        and declaration.sampling_uncertainty_included is True
        and declaration.sensor_calibration_and_correlated_error_included is True
        and declaration.residual_model_and_omitted_cause_budget_included is True
        and declaration.model_scope_and_lag_basis_agreed is True
    )


def scoped_identify(S, r, E, e, *, declaration=None, margin=0.0):
    """Require declared calibrated provenance; absence retains all uncertainty."""
    if (
        not isinstance(S, np.ndarray)
        or S.ndim != 2
        or not 1 <= len(S) <= 48
        or S.shape[1] != len(S)
    ):
        raise ValueError("require square supported NumPy matrix")
    n = len(S)
    if not _valid_declaration(declaration, n):
        return CoefficientBounds(
            ((None, None),) * n,
            ("undetermined",) * n,
            "unresolved_declared_calibration",
        )
    if E is None or e is None:
        return CoefficientBounds(
            ((None, None),) * n, ("undetermined",) * n, "missing_uncertainty_budget"
        )
    return identify(S, r, E, e, margin=margin)


def suggest_evidence(S, r, E, e, *, declaration, coefficient, margin=0.0):
    """Return an actually checked sufficient uniform budget reduction, if one exists.

    The centers and target basis stay fixed. This does not estimate the cost
    or probability of acquiring reduced uncertainty, and is not a certificate.
    """
    present = scoped_identify(S, r, E, e, margin=margin, declaration=declaration)
    if not _valid_declaration(declaration, len(S)) or E is None or e is None:
        return EvidenceRequirement(str(coefficient), "undetermined", None, None)
    if coefficient not in declaration.coefficient_ids or len(S) > 16:
        raise ValueError(
            "sensitivity supports named coefficients in up to 16-dimensional models"
        )
    j = declaration.coefficient_ids.index(coefficient)
    if present.statuses[j] != "undetermined":
        return EvidenceRequirement(
            coefficient, present.statuses[j], 1.0, present.statuses[j]
        )
    E, e = np.asarray(E, dtype=float), np.asarray(e, dtype=float)

    def evaluate(mult):
        # Outward rounding of prospective conservative budget products is
        # unnecessary: exact submitted prospective float budgets themselves
        # define the contract, not a measurement.
        return scoped_identify(
            S, r, E * mult, e * mult, margin=margin, declaration=declaration
        ).statuses[j]

    zero = evaluate(0.0)
    if zero == "undetermined":
        return EvidenceRequirement(coefficient, "undetermined", None, None)
    best, status = 0.0, zero
    # Coarse decreases suffice to produce a checked target, without declaring
    # maximality or using unobserved ground-truth labels to tune an answer.
    for mult in (0.5, 0.25, 0.125, 0.0625, 0.03125, 0.015625, 0.0078125, 0.00390625):
        predicted = evaluate(mult)
        if predicted != "undetermined":
            best, status = mult, predicted
            break
    return EvidenceRequirement(coefficient, "undetermined", best, status)
