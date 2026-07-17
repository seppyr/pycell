"""The 'test suite' pycell traces.

In a real project this would be your full, 100%-coverage suite. Here it simply
exercises every code path the app actually relies on, so the tracer learns the
exact set of live functions. Anything these tests do not touch gets stubbed.
"""

import app
import mathy


def test_scale_and_summarize():
    result = app.scale_and_summarize([10, 20, 30], 3)
    assert result["sum"] == 180
    assert result["mean"] == 60
    assert result["clamped_mean"] == 60


def test_clamp_bounds():
    assert mathy.clamp(150, 0, 100) == 100
    assert mathy.clamp(-5, 0, 100) == 0


def test_main_entrypoint():
    # Covering the entry point itself is required: pycell strips any function
    # the trace never enters, including main().
    result = app.main()
    assert result["sum"] == 180


def run():
    test_scale_and_summarize()
    test_clamp_bounds()
    test_main_entrypoint()
    print("all tests passed")


if __name__ == "__main__":
    run()
