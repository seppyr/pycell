"""End-to-end test: trace the demo, bundle it, run the bundle in isolation.

Run with:  PYTHONPATH=src python -m pytest tests/   (pytest optional)
or simply: PYTHONPATH=src python tests/test_roundtrip.py
"""

import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
DEMO = os.path.join(ROOT, "examples", "mathy_app")


def build_and_run():
    out = os.path.join(tempfile.mkdtemp(), "bundle.py")
    env = dict(os.environ, PYTHONPATH=SRC)
    # Build from inside the demo dir so `app` and `mathy` are importable.
    subprocess.run(
        [sys.executable, "-m", "pycell", "build",
         "--entry", "app.py", "--trace", "tests.py", "-o", out],
        cwd=DEMO, env=env, check=True,
    )
    bundle_src = open(out).read()
    # The bundle must not import mathy from disk; run it in an empty cwd with a
    # clean PYTHONPATH so a leaked dependency would fail loudly.
    clean = tempfile.mkdtemp()
    run = subprocess.run(
        [sys.executable, out],
        cwd=clean, env={"PATH": os.environ.get("PATH", "")},
        capture_output=True, text=True,
    )
    return bundle_src, run


def test_bundle_runs_standalone():
    bundle_src, run = build_and_run()
    assert run.returncode == 0, run.stderr
    assert "clamped_mean= 60.0" in run.stdout


def test_unused_functions_are_stubbed():
    bundle_src, _ = build_and_run()
    import base64
    import marshal
    import re
    import zlib

    blob = re.search(r"_PYCELL_BLOB = '([^']+)'", bundle_src).group(1)
    sources = marshal.loads(zlib.decompress(base64.b64decode(blob)))
    core = sources["mathy.core"][0]
    # Used functions keep their bodies; unused ones become stubs.
    assert "return a * b" in core              # multiply: kept
    assert "raise __pycell_stub__('divide')" in core   # divide: stubbed
    assert "raise __pycell_stub__('fibonacci')" in core


if __name__ == "__main__":
    test_bundle_runs_standalone()
    test_unused_functions_are_stubbed()
    print("roundtrip OK")
