"""Demo program. Uses only a slice of the `mathy` library.

Used (directly or transitively): add, multiply, mean, divide_safe, clamp.
Never used: subtract, divide, power, factorial, fibonacci.
"""

import mathy


def scale_and_summarize(values, factor):
    """Scale each value, then report a clamped mean."""
    scaled = [mathy.multiply(v, factor) for v in values]
    running = 0
    for v in scaled:
        running = mathy.add(running, v)
    avg = mathy.mean(scaled)
    return {
        "sum": running,
        "mean": avg,
        "clamped_mean": mathy.clamp(avg, 0, 100),
    }


def main():
    result = scale_and_summarize([10, 20, 30], 3)
    print("sum         =", result["sum"])
    print("mean        =", result["mean"])
    print("clamped_mean=", result["clamped_mean"])
    return result


if __name__ == "__main__":
    main()
