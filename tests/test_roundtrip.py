"""End-to-end tests: trace the demos, bundle them, run the bundles in isolation.

Run with:  PYTHONPATH=src python -m pytest tests/
or simply: PYTHONPATH=src python tests/test_roundtrip.py
"""

import base64
import marshal
import os
import re
import subprocess
import sys
import tempfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
MATHY = os.path.join(ROOT, "examples", "mathy_app")
DATEUTIL = os.path.join(ROOT, "examples", "dateutil_app")


def _embedded_sources(bundle_src):
    blob = re.search(r"_PYCELL_BLOB = '([^']+)'", bundle_src).group(1)
    return marshal.loads(zlib.decompress(base64.b64decode(blob)))


def _build(cwd, *build_args):
    out = os.path.join(tempfile.mkdtemp(), "bundle.py")
    env = dict(os.environ, PYTHONPATH=SRC)
    subprocess.run(
        [sys.executable, "-m", "pycell", "build", *build_args, "-o", out],
        cwd=cwd, env=env, check=True,
    )
    return out


def _run_isolated(bundle_path, *interpreter_flags):
    # Empty cwd + clean env (+ optionally -S) so a leaked dependency fails loudly.
    clean = tempfile.mkdtemp()
    return subprocess.run(
        [sys.executable, *interpreter_flags, bundle_path],
        cwd=clean, env={"PATH": os.environ.get("PATH", "")},
        capture_output=True, text=True,
    )


def test_mathy_bundle_runs_standalone():
    out = _build(MATHY, "--entry", "app.py", "--trace", "tests.py")
    run = _run_isolated(out)
    assert run.returncode == 0, run.stderr
    assert "clamped_mean= 60.0" in run.stdout


def test_mathy_unused_functions_are_stubbed():
    out = _build(MATHY, "--entry", "app.py", "--trace", "tests.py")
    core = _embedded_sources(open(out).read())["mathy.core"][0]
    assert "return a * b" in core                        # multiply: kept
    assert "raise __pycell_stub__('divide')" in core     # divide: stubbed
    assert "raise __pycell_stub__('fibonacci')" in core


def test_dateutil_bundle_runs_without_site_packages():
    # Real-world case: a PyPI package (pure Python) traced via pytest.
    # Requires pytest + python-dateutil in the build environment.
    try:
        import dateutil  # noqa: F401
        import pytest  # noqa: F401
    except ImportError:
        print("skipping dateutil roundtrip (pytest/dateutil not installed)")
        return
    out = _build(
        DATEUTIL, "--entry", "app.py", "--trace-pytest", "test_app.py -q"
    )
    # -S disables site-packages: dateutil can only come from the bundle.
    run = _run_isolated(out, "-S")
    assert run.returncode == 0, run.stderr
    assert "2024-02-29" in run.stdout
    sources = _embedded_sources(open(out).read())
    assert "dateutil.parser._parser" in sources
    assert "six" in sources
    # pytest infrastructure and the test module itself must not be embedded.
    assert not any(m.startswith(("_pytest", "pytest", "test_")) for m in sources)


if __name__ == "__main__":
    test_mathy_bundle_runs_standalone()
    test_mathy_unused_functions_are_stubbed()
    test_dateutil_bundle_runs_without_site_packages()
    print("roundtrip OK")
