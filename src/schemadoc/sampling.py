"""How sure can we be about a whole group after opening only some of its pages?"""

from __future__ import annotations

from math import comb


def lower_bound(hits: int, checked: int, total: int, confidence: float = 0.95) -> float:
    """One-sided lower bound for the share of pages in the group that have a feature.

    Uses the exact binomial (Clopper-Pearson) bound. If every page was checked there is nothing
    to estimate, so the true share is returned.
    """
    if checked == 0 or hits == 0:
        return 0.0
    if checked >= total:
        return hits / checked
    alpha = 1 - confidence
    low, high = 0.0, hits / checked
    for _ in range(50):
        p = (low + high) / 2
        tail = sum(comb(checked, k) * p**k * (1 - p) ** (checked - k)
                   for k in range(hits, checked + 1))
        low, high = (p, high) if tail < alpha else (low, p)
    return low


def likely_range(hits: int, checked: int, total: int) -> tuple[int, int]:
    """95% range for how many pages in the group are of this kind."""
    low = lower_bound(hits, checked, total, 0.975)
    high = 1 - lower_bound(checked - hits, checked, total, 0.975)
    return max(hits, round(low * total)), min(total, round(high * total))
