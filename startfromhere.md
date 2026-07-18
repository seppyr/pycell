# startfromhere.md — pycell continuation guide

> Everything a fresh session (human or AI) needs to pick this project up:
> what it is, why, how it's built, what happened so far, and what to do next.
> Last updated: 2026-07-18 (v0.3.0).

---

## 1. The idea (original intention)

Create a **portable package of a Python program with all libraries included,
stripped down to only what the program actually needs**:

1. Write/have a test suite for the program with **100% coverage** in all
   metrics — this defines "everything the program can do".
2. Run that suite under a **profiler** that records every method/function call.
3. Any library function **never called** during that run is replaced by a
   **stub**; everything else is kept.
4. Ship the result as **one portable artifact** — ideally a single Python file
   with everything included.

Accepted scope limits from the start: same Python (minor) version, similar OS.
Known hard cases: OS-specific code, compiled C extensions.

**Design decision made early (important):** bundle **source code**, not
`pickle`/`dill`-serialized live objects. Serializing imported modules is
fragile (C extensions, import side-effects, cyclic refs); embedding *stripped
source* behind an in-memory import hook is robust and keeps the "one `.py`
file" goal. `dill` remains a possible future fallback for genuine live state
only.

**Second design decision:** strip at **function granularity**, never finer. A
function entered ≥1× during the trace is kept whole. Stripping branches inside
live functions would break on untested-but-valid inputs. This makes coverage
a *hard contract*: an uncovered function is a missing function.

## 2. Repository layout

```
pycell/
├── README.md                  # user-facing docs
├── startfromhere.md           # this file
├── pyproject.toml             # v0.2.0, `pycell` console script, py>=3.11
├── src/pycell/
│   ├── __init__.py            # public API re-exports, __version__
│   ├── __main__.py            # CLI: python -m pycell build ...
│   ├── tracer.py              # sys.setprofile tracing → TraceResult
│   ├── stripper.py            # AST transform: stub unused function bodies
│   └── bundler.py             # emit single-file bundle w/ import hook
├── examples/
│   ├── mathy_app/             # toy demo: local `mathy` lib, script-traced
│   │   ├── app.py  tests.py  mathy/{__init__,core}.py
│   └── dateutil_app/          # real-world demo: PyPI python-dateutil, pytest-traced
│       ├── app.py  test_app.py
└── tests/test_roundtrip.py    # end-to-end: build both demos, run isolated
```

## 3. How it works (architecture)

### tracer.py
- `Tracer` context manager installs `sys.setprofile` + `threading.setprofile`.
- On every `call` event records `code_key(code) = (abs_filename,
  co_firstlineno, co_qualname)` into `TraceResult.live`.
- `__enter__` snapshots `sys.modules` as a **baseline**; after the run, only
  modules imported *during* the trace are recorded in
  `TraceResult.files_to_modules` (avoids bundling `_distutils_hack`, the test
  harness `__main__`, etc.).
- Entry points: `trace_script(path)` (runpy), `trace_module(name)`,
  `trace_pytest(args)` (imports pytest *before* baseline so pytest lands in
  baseline and is excluded; **refuses to bundle if pytest exits non-zero**;
  tags the result `from_pytest=True` so the bundler applies
  `TEST_INFRA_EXCLUDES` itself — the CLI no longer duplicates this).
- `TraceResult` also carries `baseline_files` (file → module for pre-trace
  imports), `nonpy_modules` (C extensions seen during the trace) and
  `workload_file`, so the bundler never has to inspect `sys.modules` — trace
  and build no longer need to share a process state contract.
- pycell's own frames (e.g. `Tracer.__exit__`, whose call event fires before
  the profiler is removed) are filtered out of the live set.

### stripper.py
- `strip_source(source, live)` parses with `ast`, computes
  co_qualname-compatible names (`Class.method`, `fn.<locals>.inner`), and for
  every function NOT in `live` replaces the body with
  `raise __pycell_stub__('name')` (docstring preserved, signature preserved).
- Module-level and class-level code is **never** touched (runs at import time).
- The `__pycell_stub__` helper is inserted **after** docstring +
  `from __future__ import ...` lines (bug found via dateutil: `__future__`
  must be first).
- **Line-number gotcha (solved):** for decorated functions `co_firstlineno`
  points at the *first decorator* line, but `ast.FunctionDef.lineno` points at
  the `def`. Matching uses `min(decorator linenos)` when decorators exist.
  Without this, every decorated function got wrongly stubbed.

### bundler.py
- `build_bundle(entry, trace, out)`:
  - For each traced module file: skip stdlib (`sys.stdlib_module_names` +
    path heuristic), skip excludes (`pycell` + CLI `--exclude` +
    `TEST_INFRA_EXCLUDES` in pytest mode), skip test-looking modules
    (`test_*`, `tests`, `conftest`, `*_test`); strip the rest.
  - **Package-complete mode (default):** for each embedded package, walk its
    directory and embed never-imported sibling `.py` files with *all*
    functions stubbed → lazy intra-package imports don't `ModuleNotFoundError`.
  - Non-`.py`-backed modules (C extensions) are reported in
    `report.external` — the target interpreter must provide them (detected
    from `trace.nonpy_modules`, not `sys.modules`).
  - Entry script is stripped too and embedded as the `__main__` payload; if
    the trace imported it as a module (`import app` in tests), it is *also*
    embedded under that module name so runtime imports of the entry work.
  - Output = `_RUNTIME` template: sources dict `{modname: (src, is_pkg)}`
    → `json` → `zlib` → base64 blob + ~30-line `MetaPathFinder`/`Loader`
    that `compile()`s sources on demand, then `exec`s the entry. (`json`
    replaced `marshal` in v0.3.0: marshal's format is interpreter-version
    specific, json is not.) Bundled modules get a synthetic
    `__file__`/`spec.origin` of `<pycell:modname>`.
  - **Nothing is skipped silently**: the summary lists skipped stdlib/test
    modules, names excluded packages whose functions ran during the trace
    ("excluded despite live calls"), and WARNs about live functions in
    modules that were imported before tracing started (the classic silent
    failure of v0.1/v0.2). Package-complete stubs are counted separately
    from trace-stripped modules.

### CLI
```
python -m pycell build --entry app.py [--trace tests.py | --trace-pytest "tests/ -q"]
                       -o out.py [--include-stdlib] [--exclude a,b]
                       [--no-package-complete]
```

## 4. Development log (what has been proven)

**Session 1 (v0.1.0)** — core pipeline built and verified:
- mathy demo: 10-function lib, 5 used → bundle 3.1 KB, runs in a clean dir
  with `mathy` absent from disk. Unused fns raise clear stub errors.
- *Lesson 1:* first build failed at runtime because the test suite never called
  `main()` → `main()` stubbed → crash. Coverage really is a hard contract.
- *Lesson 2:* naive `sys.modules` snapshot bundled `_distutils_hack` and the
  test harness → fixed via baseline diff in the tracer.

**Session 2 (v0.2.0)** — real-world validation:
- Added `trace_pytest` + `--trace-pytest` (pytest excluded via baseline +
  `TEST_INFRA_EXCLUDES`; test modules filtered by name heuristic).
- Added package-complete mode (see above).
- **Real PyPI package bundled successfully**: `python-dateutil` (+`six`),
  traced via 3 pytest tests → 19 modules embedded, 75/378 functions kept,
  53 KB single file, **runs under `python3 -S`** (site-packages disabled →
  proves dateutil comes from the bundle, not disk).
- *Bug found & fixed:* stub helper prepended before `from __future__` imports
  → SyntaxError. Helper now AST-inserted after docstring/future imports.
- *Bug found & fixed:* decorated functions always stubbed (decorator lineno
  mismatch, see stripper notes above).

**Session 3 (v0.3.0)** — worked through `review.md`'s open findings:
- All silent exclusions made loud (summary lines + warnings, see bundler
  notes above); package-complete stubs reported separately.
- Decorator matching hardened: accepts the trace hit on the decorator line
  *or* the `def` line (co_firstlineno behavior is CPython-version-sensitive),
  plus an explicit always-running regression test (decorated + `__future__`).
- `TEST_INFRA_EXCLUDES` moved out of the CLI into `build_bundle` via
  `TraceResult.from_pytest`; `--trace`/`--trace-pytest` mutually exclusive.
- Bundled modules get `__file__`/origin (`<pycell:mod>`); entry embeddable
  as a module; external detection decoupled from `sys.modules`;
  `marshal` → `json` payload; pre-trace-import warning implemented.
- Cleanups: `iter_live` dead code removed, stub helper only inserted when
  needed, package-complete no longer descends into non-package dirs, test
  suite caches builds and skips properly under pytest.

**Verification:** `PYTHONPATH=src python tests/test_roundtrip.py` → "roundtrip
OK" (needs `pip install pytest python-dateutil` for the full suite; degrades
gracefully without).

## 5. Known limitations (current, honest)

- C extensions → `external`, must exist on target. No fallback handling yet.
- Package **data files** (templates, tz databases, certs) not embedded.
  `importlib.resources`/`__file__`-relative access inside bundles will fail.
- `__file__` inside bundled modules is synthetic (`<pycell:mod>`) since
  v0.3.0: introspection works, path math on it does not.
- Dynamic imports of modules *outside* any bundled package are invisible to
  the trace and will be missing.
- Callbacks registered-but-not-invoked during trace get stubbed.
- Namespace packages (no `__init__.py`) untested.
- `pkgutil`/`pkg_resources`-style plugin discovery won't see bundled modules.

## 6. Next steps (prioritized roadmap)

1. **Trace-vs-coverage check** *(high value, easy)*: optionally consume a
   `coverage.py` report and warn about functions covered by tests but absent
   from the trace (or vice versa) — catches the `main()` class of failure at
   build time instead of runtime.
2. **Data file embedding**: embed package data files (base64) and serve them
   via a `get_data`-capable loader (`importlib.abc.ResourceReader`), so
   `importlib.resources` works inside bundles.
3. **`__file__`/`__spec__` fidelity**: ~~set sensible `__file__` values~~
   (done in v0.3.0: synthetic `<pycell:mod>` origin). Still open: test
   stdlib-adjacent behaviors (`inspect.getsource` will fail today — decide
   whether to care).
4. **C-extension strategy**: at minimum a preflight report ("bundle requires:
   numpy (C) on target"); possibly a sidecar wheel-download requirements list
   emitted next to the bundle.
5. **Bigger real-world targets**: try `jinja2` (has optional C dep markupsafe
   with a pure-Python fallback — interesting: trace sees the C path, runtime
   uses the fallback; the fallback's functions would be stubbed! Likely needs
   "keep whole module if its C sibling was traced" logic), then `requests`
   (has C deps → external).
6. **Multi-run trace merging**: `pycell trace` subcommand writing a `.json`
   live-set; `pycell build --from-trace a.json b.json` to union several
   workloads (tests + real smoke runs).
7. **Stub telemetry mode**: `--stub-mode warn` where stubs log-and-return-None
   instead of raising, for soak-testing which stubs are actually hit.
8. **Stdlib bundling** (`--include-stdlib`) is implemented but untested.
9. Packaging polish: publish to PyPI? ~~CI (GitHub Actions: run roundtrip on
   3.11/3.12/3.13)~~ (done: `.github/workflows/ci.yml`), ruff config.

## 7. Session/infrastructure notes (for the next Claude session)

- Sessions started from `seppyr/pycell` have the repo in scope, and **pushing
  works** since 2026-07-18, when the Claude GitHub app was granted write
  access to the repo. If pushes return 403 (`Resource not accessible by
  integration`) again, the app's "Contents: Read and write" permission at
  github.com/settings/installations is the first place to check — that was
  the cause both times it happened.
- Current development branch: `claude/upload-tar-gz-files-zwc1oc`. History:
  v1 was imported from a tarball as a clean baseline commit, v2 (this
  version) applied on top; the earlier branch name
  `claude/loving-fermat-b3mpsb` from the un-pushable session is obsolete.
- `review.md` in the repo root holds a two-part code review (v1, plus the
  v2 delta) with a status table of open findings — read it before picking
  new work; it overlaps with and refines the §6 roadmap.
- Containers are ephemeral: the local clone dies between sessions. This file
  is the durable context. The environment has Python 3.11.15;
  `pip install pytest python-dateutil` is needed each session.

## 8. Quick-start for the next session

```bash
git clone https://github.com/seppyr/pycell && cd pycell
pip install pytest python-dateutil
PYTHONPATH=src python tests/test_roundtrip.py     # expect: roundtrip OK
# then pick an item from §6
```
