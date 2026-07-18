"""Toy math functions. Some are used by the app; many are not."""


def add(a, b):
    """Return a + b."""
    return a + b


def subtract(a, b):
    """Return a - b."""
    return a - b


def multiply(a, b):
    """Return a * b."""
    return a * b


def divide(a, b):
    """Return a / b (UNUSED by the app -> should be stubbed)."""
    if b == 0:
        raise ZeroDivisionError("cannot divide by zero")
    return a / b


def power(base, exp):
    """Return base ** exp (UNUSED -> stubbed)."""
    result = 1
    for _ in range(exp):
        result = multiply(result, base)
    return result


def factorial(n):
    """Return n! (UNUSED -> stubbed)."""
    if n < 0:
        raise ValueError("negative")
    out = 1
    for i in range(2, n + 1):
        out *= i
    return out


def fibonacci(n):
    """Return the n-th Fibonacci number (UNUSED -> stubbed)."""
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a


def mean(values):
    """Return the arithmetic mean of values (USED by the app)."""
    total = 0
    for v in values:
        total = add(total, v)
    return divide_safe(total, len(values))


def divide_safe(a, b):
    """Internal helper used by mean (USED, transitively)."""
    return a / b if b else 0


def clamp(value, low, high):
    """Constrain value to [low, high] (USED by the app)."""
    if value < low:
        return low
    if value > high:
        return high
    return value
