# pycell

**Trace-guided tree-shaking + single-file bundling for Python.**

`pycell` packages a Python program together with its third-party dependencies
into **one self-contained `.py` file** — and along the way strips out every
library function the program never actually calls.

Python is too dynamic for static dead-code elimination to be safe. So pycell
takes the opposite approach: **observe** what really runs.

## The pipeline

1. **Trace.** Run a workload — ideally your **100%-coverage test suite** — under
   a profiler (`sys.setprofile`). Every Python function that is *entered* is
   recorded by a stable identity: `(file, first_line, qualified_name)`.
2. **Strip.** Parse each dependency with `ast`. Any function never entered has
   its body replaced by a stub that raises if called. Signatures, decorators,
   class bodies and all module-level code are preserved verbatim.
3. **Bundle.** Embed the stripped sources (compressed, `json` + `zlib` +
   base64) into a single `.py`. A ~30-line in-memory `MetaPathFinder` serves
   those sources at import time; the entry module then runs as `__main__`.
   The build summary reports every skipped/excluded module category and warns
   when live code could not be bundled — nothing is dropped silently.

No `pickle`, no `dill`, no live-object serialization — just **source** plus a
tiny import hook. That's far more robust than serializing imported modules.

## Usage

```bash
# Trace a plain script workload:
python -m pycell build --entry app.py --trace tests.py -o dist/app_bundle.py

# Or trace a pytest session (test files & pytest itself are never bundled):
python -m pycell build --entry app.py --trace-pytest "tests/ -q" -o dist/app_bundle.py

python dist/app_bundle.py   # runs anywhere, no deps on disk
```

If `--trace`/`--trace-pytest` is omitted, the entry script itself is run as
the workload. Other flags: `--include-stdlib`, `--exclude name1,name2`,
`--no-package-complete`.

## Examples

**Toy demo** (`examples/mathy_app`): a 10-function library of which the app
uses 5 — the bundle keeps those 5 and stubs the rest. ~3 KB output.

```bash
cd examples/mathy_app
PYTHONPATH=../../src python -m pycell build --entry app.py --trace tests.py -o /tmp/b.py
cd /tmp && python b.py     # `mathy` is nowhere on disk — still works
```

**Real-world demo** (`examples/dateutil_app`): an app using
[python-dateutil](https://pypi.org/project/python-dateutil/) from PyPI, traced
via its pytest suite. 19 modules embedded (incl. `six`), 75 of 378 functions
kept, ~53 KB single file.

```bash
cd examples/dateutil_app
PYTHONPATH=../../src python -m pycell build --entry app.py \
    --trace-pytest "test_app.py -q" -o /tmp/d.py
python -S /tmp/d.py        # -S disables site-packages: dateutil comes from the bundle
```

## Package-complete mode

For every embedded package, pycell also embeds its sibling `.py` files that
were *never imported* during the trace — with **every** function stubbed. Lazy
intra-package imports (`from . import x` inside a rarely-taken branch) then
import fine and only fail if a stripped function is actually *called*, with a
clear error naming the function. Disable with `--no-package-complete`.

## Why function granularity

pycell strips at **function granularity** — a function entered even once is kept
*whole*. It deliberately does **not** strip individual branches inside a live
function: with real (non-test) inputs a kept function may take a path your tests
never did. Keeping whole function bodies is the safe boundary.

The flip side is a hard contract: **your trace must cover every path the program
runs at runtime.** If `main()` is only reachable at runtime and your tests never
call it, it gets stubbed. (Both demo suites explicitly cover `main()` for
exactly this reason.)

## Known limitations

These are inherent to the approach, not bugs:

- **C / compiled extensions** (`.so`/`.pyd`, e.g. `numpy`, `pydantic-core`)
  cannot be inlined as source. pycell reports them as *external* and the target
  interpreter must provide them.
- **Standard library** is assumed present on the target and is not embedded
  (pass `--include-stdlib` to embed pure-Python stdlib modules anyway).
- **Same Python minor version + similar OS** is the supported scope. Bundles are
  source, so they're portable across that; OS-specific paths and platform code
  are your responsibility.
- **Dynamic imports outside bundled packages** that the trace never exercises
  will be missing. Within bundled packages, package-complete mode covers them.
- A function only *referenced* during the trace (e.g. a callback registered but
  invoked outside the traced window) will be stubbed.
- **Threads started before tracing begins** are invisible to the profiler
  (`threading.setprofile` only affects new threads); their calls look dead.
- **Modules imported before tracing starts** are not bundled — the build now
  warns loudly when live code falls in this category, but the fix is on you:
  import dependencies inside the traced workload.
- Bundled modules get a synthetic `__file__` (`<pycell:modname>`), so plain
  introspection works, but **path-relative data access** and
  **non-`.py` data files** inside packages (templates, certificates, timezone
  databases) do not work yet.

## Development

```bash
pip install pytest python-dateutil       # dev deps for the full test suite
PYTHONPATH=src python tests/test_roundtrip.py    # prints "roundtrip OK"
```

See `startfromhere.md` for project intent, progress log and roadmap.

## Status

Experimental proof of concept — works end-to-end for pure-Python dependencies
(including real PyPI packages) on a matching interpreter.
