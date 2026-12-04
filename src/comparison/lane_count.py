"""Lane counts: compare only recognized integer values."""
from src.comparison.common import compare_basic


def compare(expected: dict, observed: dict, field: str) -> dict:
    return compare_basic(expected, observed, field)
