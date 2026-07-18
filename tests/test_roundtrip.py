"""End-to-end tests: trace the demos, bundle them, run the bundles in isolation.

Run with:  PYTHONPATH=src python -m pytest tests/
or simply: PYTHONPATH=src python tests/test_roundtrip.py
"""

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
MATHY = os.path.join(ROOT, "examples", "mathy_app")
DATEUTIL = os.path.join(ROOT, "examples", "dateutil_app")

_build_cache: dict[tuple, str] = {}


def _embedded_sources(bundle_path):
    with open(bundle_path, encoding="utf-8") as fh:
        bundle_src = fh.read()
    blob = re.search(r"_PYCELL_BLOB = '([^']+)'", bundle_src).group(1)
    return json.loads(zlib.decompress(base64.b64decode(blob)).decode("utf-8"))


def _build(cwd, *build_args):
    key = (cwd, build_args)
    if key not in _build_cache:  # bundling is subprocess-slow: build once
        out = os.path.join(tempfile.mkdtemp(), "bundle.py")
        env = dict(os.environ, PYTHONPATH=SRC)
        subprocess.run(
            [sys.executable, "-m", "pycell", "build", *build_args, "-o", out],
            cwd=cwd, env=env, check=True,
        )
        _build_cache[key] = out
    return _build_cache[key]


def _run_isolated(bundle_path, *interpreter_flags):
    # Empty cwd + clean env (+ optionally -S) so a leaked dependency fails loudly.
    clean = tempfile.mkdtemp()
    return subprocess.run(
        [sys.executable, *interpreter_flags, bundle_path],
        cwd=clean, env={"PATH": os.environ.get("PATH", "")},
        capture_output=True, text=True,
    )


def _skip(reason):
    if "pytest" in sys.modules:  # under pytest a silent return would count as a pass
        import pytest

        pytest.skip(reason)
    print(f"skipping: {reason}")


def test_mathy_bundle_runs_standalone():
    out = _build(MATHY, "--entry", "app.py", "--trace", "tests.py")
    run = _run_isolated(out)
    assert run.returncode == 0, run.stderr
    assert "clamped_mean= 60.0" in run.stdout


def test_mathy_unused_functions_are_stubbed():
    out = _build(MATHY, "--entry", "app.py", "--trace", "tests.py")
    core = _embedded_sources(out)["mathy.core"][0]
    assert "return a * b" in core                        # multiply: kept
    assert "raise __pycell_stub__('divide')" in core     # divide: stubbed
    assert "raise __pycell_stub__('fibonacci')" in core


def test_decorated_and_future_import_functions_survive():
    """Regression: decorated live functions must be kept (co_firstlineno points
    at the decorator line), and the stub helper must not break modules that
    start with `from __future__` imports."""
    proj = tempfile.mkdtemp()
    lib = os.path.join(proj, "decolib")
    os.makedirs(lib)
    with open(os.path.join(lib, "__init__.py"), "w", encoding="utf-8") as fh:
        fh.write(textwrap.dedent('''\
            """Regression fixture."""
            from __future__ import annotations

            import functools

            def deco(f):
                @functools.wraps(f)
                def wrapper(*a, **k):
                    return f(*a, **k)
                return wrapper

            @deco
            def decorated(x: int) -> int:
                return x + 1

            @deco
            def unused(x: int) -> int:
                return x - 1
        '''))
    with open(os.path.join(proj, "app.py"), "w", encoding="utf-8") as fh:
        fh.write(textwrap.dedent('''\
            import decolib
            print("result:", decolib.decorated(41))
            print("file:", decolib.__file__)
        '''))
    out = _build(proj, "--entry", "app.py")
    run = _run_isolated(out)
    assert run.returncode == 0, run.stderr
    assert "result: 42" in run.stdout
    # Bundled modules expose a synthetic __file__ instead of crashing (§1.2).
    assert "file: <pycell:decolib>" in run.stdout
    src = _embedded_sources(out)["decolib"][0]
    assert "return x + 1" in src                          # decorated: kept
    assert "raise __pycell_stub__('unused')" in src       # unused: stubbed


def test_entry_importable_as_module():
    """When the trace imported the entry as a module (`import app`), the
    bundle must serve that import at runtime too."""
    proj = tempfile.mkdtemp()
    with open(os.path.join(proj, "helper.py"), "w", encoding="utf-8") as fh:
        fh.write("import app\n\ndef double(x):\n    return app.base() + x\n")
    with open(os.path.join(proj, "app.py"), "w", encoding="utf-8") as fh:
        fh.write(textwrap.dedent('''\
            def base():
                return 21

            def main():
                import helper
                print("doubled:", helper.double(21))

            if __name__ == "__main__":
                main()
        '''))
    with open(os.path.join(proj, "run_all.py"), "w", encoding="utf-8") as fh:
        fh.write("import app\napp.main()\n")
    out = _build(proj, "--entry", "app.py", "--trace", "run_all.py")
    run = _run_isolated(out)
    assert run.returncode == 0, run.stderr
    assert "doubled: 42" in run.stdout


def test_dateutil_bundle_runs_without_site_packages():
    # Real-world case: a PyPI package (pure Python) traced via pytest.
    # Requires pytest + python-dateutil in the build environment.
    try:
        import dateutil  # noqa: F401
        import pytest  # noqa: F401
    except ImportError:
        _skip("dateutil roundtrip needs pytest and python-dateutil installed")
        return
    out = _build(
        DATEUTIL, "--entry", "app.py", "--trace-pytest", "test_app.py -q"
    )
    # -S disables site-packages: dateutil can only come from the bundle.
    run = _run_isolated(out, "-S")
    assert run.returncode == 0, run.stderr
    assert "2024-02-29" in run.stdout
    sources = _embedded_sources(out)
    assert "dateutil.parser._parser" in sources
    assert "six" in sources
    # pytest infrastructure and the test module itself must not be embedded.
    assert not any(m.startswith(("_pytest", "pytest", "test_")) for m in sources)


if __name__ == "__main__":
    test_mathy_bundle_runs_standalone()
    test_mathy_unused_functions_are_stubbed()
    test_decorated_and_future_import_functions_survive()
    test_entry_importable_as_module()
    test_dateutil_bundle_runs_without_site_packages()
    print("roundtrip OK")
