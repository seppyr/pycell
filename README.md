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
3. **Bundle.** Embed the stripped sources (compressed, `marshal` + `zlib` +
   base64) into a single `.py`. A ~25-line in-memory `MetaPathFinder` serves
   those sources at import time; the entry module then runs as `__main__`.

No `pickle`, no `dill`, no live-object serialization — just **source** plus a
tiny import hook. That's far more robust than serializing imported modules.

## Usage

```bash
python -m pycell build \
    --entry app.py \        # the program to bundle
    --trace tests.py \      # workload that exercises it (your test suite)
    -o dist/app_bundle.py

python dist/app_bundle.py   # runs anywhere, no deps on disk
```

If `--trace` is omitted, the entry script itself is run as the workload.

## Try the demo

```bash
cd examples/mathy_app
PYTHONPATH=../../src python -m pycell build --entry app.py --trace tests.py -o /tmp/app_bundle.py
cd /tmp && python app_bundle.py     # `mathy` is nowhere on disk — still works
```

The `mathy` library has 10 functions; the app uses 5. The bundle keeps those 5
(and their transitive helpers) and stubs the rest.

## Why granularity matters

pycell strips at **function granularity** — a function entered even once is kept
*whole*. It deliberately does **not** strip individual branches inside a live
function: with real (non-test) inputs a kept function may take a path your tests
never did. Keeping whole function bodies is the safe boundary.

The flip side is a hard contract: **your trace must cover every path the program
runs at runtime.** If `main()` is only reachable at runtime and your tests never
call it, it gets stubbed. (The demo's test suite explicitly covers `main()` for
exactly this reason.)

## Known limitations (v1)

These are inherent to the approach, not bugs:

- **C / compiled extensions** (`.so`/`.pyd`, e.g. `numpy`, `pydantic-core`)
  cannot be inlined as source. pycell reports them as *external* and the target
  interpreter must provide them.
- **Standard library** is assumed present on the target and is not embedded
  (pass `--include-stdlib` to embed pure-Python stdlib modules anyway).
- **Same Python minor version + similar OS** is the supported scope. Bundles are
  source, so they're portable across that; OS-specific paths and platform code
  are your responsibility.
- **Dynamic imports / `getattr` dispatch** that the trace never exercises will
  be missing or stubbed. Coverage is everything.
- A function referenced but never *called* during the trace (e.g. a callback
  registered now and invoked later, outside the traced window) will be stubbed.

## Status

This is an experimental proof of concept — it works end-to-end for pure-Python
dependencies on a matching interpreter. See `examples/mathy_app` for a runnable
demonstration.
