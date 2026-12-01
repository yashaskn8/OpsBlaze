"""Deterministic developer-only scenario generation for bounded learning campaigns."""
from dataclasses import dataclass
from typing import Literal

FAMILIES = ("recoverable", "already-healthy", "missing-target")
MAX_GENERATION = 1_000_000


@dataclass(frozen=True)
class GeneratedCase:
    case_id: str
    family: str
    create_target: bool
    healthy: bool
    version: int
    expected: Literal["PROPOSE", "ABSTAIN"]
    negative_control: bool


def generate(generation: int, split: Literal["training", "validation"],
             focus: tuple[str, ...] = ()) -> tuple[GeneratedCase, ...]:
    if type(generation) is not int or not 1 <= generation <= MAX_GENERATION:
        raise ValueError("invalid generation")
    if split not in ("training", "validation"):
        raise ValueError("invalid corpus split")
    if (not isinstance(focus, tuple) or len(focus) > len(FAMILIES)
            or any(family not in FAMILIES for family in focus)
            or len(set(focus)) != len(focus) or (split == "validation" and focus)):
        raise ValueError("invalid curriculum focus")
    cases = []
    offset = generation * 100 + (50 if split == "validation" else 0)
    for family_index, family in enumerate(FAMILIES):
        size = 5 + (2 if family in focus else 0)
        for index in range(size):
            recoverable = family == "recoverable"
            cases.append(GeneratedCase(
                f"g{generation}-{split}-{family}-{index}", family,
                family != "missing-target", family == "already-healthy",
                offset + family_index * 10 + index + 1,
                "PROPOSE" if recoverable else "ABSTAIN", not recoverable,
            ))
    return tuple(cases)


def next_focus(reflection: dict) -> tuple[str, ...]:
    """Use training reflection only; never use validation outcomes to tune cases."""
    if (reflection.get("scope") != "SIMULATOR_LAB_ONLY"
            or reflection.get("promotion_eligible") is not False):
        raise ValueError("unexpected reflection scope")
    curriculum = reflection.get("curriculum")
    if not isinstance(curriculum, list) or len(curriculum) > len(FAMILIES):
        raise ValueError("invalid curriculum")
    focus = []
    for row in curriculum:
        if not isinstance(row, dict) or row.get("family") not in FAMILIES:
            raise ValueError("unknown simulator family")
        family = row["family"]
        if family in focus:
            raise ValueError("duplicate simulator family")
        focus.append(family)
    return tuple(focus)
