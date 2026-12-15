"""Datecode value facts.

The written datecode is preserved on the AST node. A datecode at or above the
established 2,000,000,000 threshold has an effective reduced value obtained by
subtracting the threshold once; comparisons use that effective value.
"""

from __future__ import annotations

__all__ = ["DATE_CODE_REDUCTION", "effective_datecode"]

DATE_CODE_REDUCTION = 2_000_000_000


def effective_datecode(datecode: int | None) -> int | None:
    """Return the effective reduced datecode for *datecode*, preserving absence."""
    if datecode is None:
        return None
    if datecode >= DATE_CODE_REDUCTION:
        return datecode - DATE_CODE_REDUCTION
    return datecode
