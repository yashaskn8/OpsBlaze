"""Preserve disagreement between two observational structure estimators.

This is a collection of hypotheses, not statistical coverage or an equivalence
class. Unlisted triples can also be present. A point-ranked edge is never a
causal certificate.
"""

from dataclasses import dataclass

from scripts.genesis18_innovation import innovations
from scripts.genesis20_spectral_graph import infer

Edge = tuple[int, int, int]


@dataclass(frozen=True)
class GraphViews:
    preferred: frozenset[Edge]
    original: frozenset[Edge]

    @property
    def both_prefer(self) -> frozenset[Edge]:
        return self.preferred & self.original

    @property
    def disputed(self) -> frozenset[Edge]:
        return self.preferred ^ self.original

    @property
    def possible_in_these_views(self) -> frozenset[Edge]:
        return self.preferred | self.original

    @property
    def certified(self) -> bool:
        return False


def rank_with_alternative(x, order=6) -> GraphViews:
    """Keep both complete named alternatives; never classify absent as impossible."""
    return GraphViews(frozenset(infer(x, order)), frozenset(innovations(x, order)))
