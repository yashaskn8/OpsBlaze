"""Explicit scope gate for conditional higher-order residual moment evidence."""

from dataclasses import dataclass

from scripts.genesis29_residual_cumulants import identify


@dataclass(frozen=True)
class DeclaredResidualMomentModel:
    exact_population_covariance_reference: str
    tensor_and_error_budget_reference: str
    mean_shift_and_error_budget_reference: str
    linear_mechanism_reference: str
    independent_noise_reference: str
    exhaustive_candidate_family_reference: str
    fully_observed_scope_reference: str
    exact_covariance_justified: bool
    tensor_error_budget_justified: bool
    mean_change_budget_justified: bool
    complete_linear_independent_error_family_justified: bool
    no_unobserved_common_causes_justified: bool


def scoped_identify(
    cov, K, E, shift, graphs, *, declaration=None, margin=0.1, shift_error=None
):
    """Missing declarations retain all graph alternatives and unknown effects.

    References are unauthenticated caller data, not verified evidence of
    independence or causal sufficiency. No actual certification follows.
    """
    d = declaration
    valid = (
        isinstance(d, DeclaredResidualMomentModel)
        and all(
            isinstance(ref, str) and ref.strip()
            for ref in (
                d.exact_population_covariance_reference,
                d.tensor_and_error_budget_reference,
                d.mean_shift_and_error_budget_reference,
                d.linear_mechanism_reference,
                d.independent_noise_reference,
                d.exhaustive_candidate_family_reference,
                d.fully_observed_scope_reference,
            )
        )
        and d.exact_covariance_justified is True
        and d.tensor_error_budget_justified is True
        and d.mean_change_budget_justified is True
        and d.complete_linear_independent_error_family_justified is True
        and d.no_unobserved_common_causes_justified is True
    )
    return identify(
        cov,
        K,
        E,
        shift,
        graphs,
        complete=valid,
        causal_sufficiency=valid,
        margin=margin,
        shift_error=shift_error,
    )
