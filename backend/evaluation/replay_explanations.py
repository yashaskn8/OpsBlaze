"""Interpret local deterministic replay results. No execution or repair authority."""

from itertools import combinations

_MAX_INPUTS = 16


def minimal_repairs(
    names: tuple[str, ...],
    outcomes: dict[frozenset[str], bool],
) -> set[frozenset[str]]:
    """Return every inclusion-minimal observed recovery of width at most two.

    The empty key records the unchanged failing request. Each other key
    names inputs replaced by their matched reference values. All outcomes
    must describe the same pure computation, request and reference.
    An empty result means there was no observed one- or two-input repair.
    """
    if (
        type(names) is not tuple
        or not 1 <= len(names) <= _MAX_INPUTS
        or any(type(name) is not str or not name or len(name) > 128 for name in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("invalid input roster")
    if len(outcomes) > 1 + _MAX_INPUTS * (_MAX_INPUTS + 1) // 2:
        raise ValueError("replay table exceeds the comparison budget")
    if outcomes.get(frozenset()) is not False:
        raise ValueError("a failed unchanged observation is required")
    inputs = set(names)
    for key, success in outcomes.items():
        if (
            type(key) is not frozenset
            or len(key) > 2
            or type(success) is not bool
            or not key <= inputs
        ):
            raise ValueError("invalid replay observation")
    # The keys are distinct subsets of the measured inputs. Equality with
    # the total possible number therefore implies complete coverage.
    if len(outcomes) != 1 + len(inputs) * (len(inputs) + 1) // 2:
        raise ValueError("missing single or paired comparison")
    singles = {name for name in inputs if outcomes[frozenset([name])]}
    minimal = {frozenset([name]) for name in singles}
    for pair in combinations(inputs - singles, 2):
        if outcomes[frozenset(pair)]:
            minimal.add(frozenset(pair))
    return minimal
