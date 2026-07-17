"""A small toy 'library' to demonstrate pycell stripping.

Only a few of these functions are used by the demo app; the rest should end up
stubbed in the bundle.
"""

from .core import (
    add,
    clamp,
    divide,
    factorial,
    fibonacci,
    mean,
    multiply,
    power,
    subtract,
)

__all__ = [
    "add",
    "subtract",
    "multiply",
    "divide",
    "power",
    "factorial",
    "fibonacci",
    "mean",
    "clamp",
]
