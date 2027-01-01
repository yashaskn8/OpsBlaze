"""Gaussian observation-equivalence control, including mixed opposite-sign effects."""

import json
import math


def compare():
    # X_t = a H_t + sqrt(1 - a^2) U_t.
    # Y_(t+1) = b X_t + c H_t + sigma V_(t+1).
    # H,U,V are mutually independent standard white Gaussian innovations.
    a, r = 0.8, 0.48
    radius = abs(a) * math.sqrt((1 - r * r) / (1 - a * a))
    panel = []
    for direct in (-0.2, 0.0, 0.2, r):
        shared = (r - direct) / a
        residual = 1 - direct * direct - shared * shared - 2 * direct * shared * a
        assert residual >= 0
        covariance = direct + a * shared
        variance = (
            direct * direct + shared * shared + 2 * a * direct * shared + residual
        )
        assert abs(covariance - r) < 1e-15 and abs(variance - 1) < 1e-15
        panel.append(
            dict(
                direct_per_unit_intervention=direct,
                latent_loading=shared,
                innovation_variance=residual,
                observational_lag_covariance=covariance,
                observational_target_variance=variance,
            )
        )
    # Joint Gaussian laws with same full covariance coincide, not just sample correlations.
    # All other temporal covariances vanish. Fixing X cuts its incoming H/U arrows
    # and changes E[Y] by b for a unit shift; it need not equal r.
    return {
        "r": r,
        "a": a,
        "compatible_intervention_effect_interval": [r - radius, r + radius],
        "conditional_assumptions": "standardized scalar Gaussian, independent white innovations, one lag, known a, free c, nonnegative residual variance",
        "distinct_mechanisms": panel,
        "universal_identification": False,
    }


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2))
