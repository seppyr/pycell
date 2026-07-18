# Code review — pycell

- **Part 1** reviews the initial import (v0.1.0).
- **Part 2** (appended below) reviews the changes brought in by the second
  version (v0.2.0) and updates the status of every Part 1 finding.
- **Part 3** (at the end) is the resolution log for v0.3.0, which implemented
  the open findings of Parts 1–2 in the §11 priority order.

# Part 1: review of v1 (v0.1.0)

Scope: full review of the initial import (tracer, stripper, bundler, CLI, demo,
tests, packaging). Verified on Python 3.11.15; the roundtrip test suite passes
(`PYTHONPATH=src python tests/test_roundtrip.py` → `roundtrip OK`).

**Overall verdict:** the architecture is sound and well-documented — tracing
with `sys.setprofile`, stripping via `ast` at function granularity, and
bundling source behind a `MetaPathFinder` is the right set of trade-offs for
the stated scope. The demo pipeline works. However, there is one **confirmed
correctness bug that breaks any real-world library using decorators**, and a
handful of design gaps that will bite as soon as the tool leaves the toy
example.

---

## 1. Bugs (confirmed)

### 1.1 Decorated functions are always stubbed, even when live — CRITICAL

`stripper.py` matches on `(FunctionDef.lineno, qualname)` while the tracer
records `(code.co_firstlineno, co_qualname)`. For a **decorated** function
these disagree: since Python 3.8, `ast.FunctionDef.lineno` is the line of the
`def` keyword, but `co_firstlineno` is the line of the **first decorator**.
The result: any decorated function is never found in the live set and gets
stubbed, no matter how often it ran.

Reproduced end-to-end: a library with

```python
@deco
def decorated(x):
    return x + 1
```

builds without complaint, then the bundle crashes at runtime with
`RuntimeError: pycell: function 'wrapper' was stripped...`. Both the decorated
function *and* the `@functools.wraps`-decorated inner `wrapper` are affected —
i.e. essentially every decorator-using codebase (Flask routes, `functools`,
`dataclasses` methods with wrappers, pytest fixtures, ...).

**Fix:** in `_Stripper._process`, compute the match line as
`node.decorator_list[0].lineno` when decorators are present, else
`node.lineno`. Add a regression test with a decorated live function.

### 1.2 Bundled modules have no `__file__` / `__spec__.origin` — HIGH

`_PycellFinder` creates specs via `spec_from_loader(name, self, ...)` with no
`origin`, and `exec_module` never sets `module.__file__`. Any bundled library
that does `os.path.dirname(__file__)` (extremely common — data files,
templates, version files) dies with `AttributeError: __file__`.

**Fix:** set `origin="<pycell:%s>" % name` on the spec (or assign
`module.__file__` in `exec_module`) so introspection at least gets a string.
Document that path-relative data-file access still cannot work — that is
inherent — but don't let plain introspection crash.

### 1.3 Modules imported before tracing are silently dropped — HIGH

`Tracer.__enter__` snapshots `sys.modules` as a baseline and
`_snapshot_modules` skips everything in it. The intent (ignore interpreter
bootstrap and pycell itself) is right, but the mechanism is order-dependent:
any module that happens to be imported **before** the trace starts — a `.pth`
site hook pulling in a third-party package, or a programmatic caller who
imported the target library before calling `trace_script` — is silently
excluded from the bundle and the bundle then fails at runtime with
`ModuleNotFoundError`.

**Fix (minimum):** after the trace, detect live functions whose file belongs
to a baseline (non-stdlib) module and emit a loud warning that the module was
not bundled. Better: build the exclusion from an explicit allowlist
(interpreter bootstrap + `pycell.*`) rather than "whatever was already
imported".

### 1.4 The entry script cannot also be imported as a module — MEDIUM

`build_bundle` skips the entry file when embedding
(`if filename == entry_abs: continue`) and embeds it only as the `__main__`
payload. If any bundled module does `import app` (the entry's module name) at
runtime — a common pattern in apps whose tests do exactly that — the import
falls through the finder and fails. The demo dodges this because only
`tests.py` (trace-time) imports `app`.

**Fix:** also embed the entry under its module name, guarded so the module
body doesn't run twice; or at least detect the situation (entry present in
`files_to_modules`) and warn.

---

## 2. Design risks

### 2.1 `build_bundle` reads global `sys.modules` for external detection

The C-extension scan in `build_bundle` walks `sys.modules` **at build time**,
which only works because trace and build happen to run in the same process.
Anyone constructing a `TraceResult` differently (e.g. tracing in a subprocess,
which is where this design should eventually go — see 2.3) gets a wrong
`external` report. Move the snapshot into `TraceResult` (the tracer already
snapshots modules) so the bundler consumes only the trace object.

### 2.2 `marshal` ties the bundle to interpreter internals

The blob is `marshal.dumps` → `zlib` → `base64`, decoded with `marshal.loads`
on the **target** interpreter. The marshal format is explicitly documented as
unstable across Python versions. The payload is just
`dict[str, tuple[str, bool]]`, so `json` would work identically, cost a few
percent in size pre-compression, and remove one version-coupling for free
(the README's "same minor version" constraint would then rest only on the
source-level requirements).

### 2.3 In-process tracing pollutes and is polluted

`trace_script` runs the workload in pycell's own process: `sys.modules`,
global state, `sys.argv` swapping, and workload crashes all interleave with
the tool. The subprocess-based test works around this from the outside.
Longer-term the trace should run in a child process with the live set
serialized back; short-term, at least document that `trace_script` mutates
interpreter state.

### 2.4 Thread coverage is partial

`threading.setprofile` only affects threads started **after** the call;
threads already running when tracing begins are invisible, and their calls
will be stubbed. Worth a sentence in the README's limitations list.

### 2.5 Stubbed generators/async functions change failure timing

A stubbed generator raises at *call* time instead of first iteration, and a
stubbed async function raises before an `await` can happen. For a
raise-on-use stub this is acceptable — arguably better (fails earlier) — but
it should be a documented, deliberate choice.

---

## 3. Code quality / smaller items

- **`tracer.iter_live`** is a `@dataclass` *class* masquerading as a
  lowercase function, is exported nowhere, and is unused. Delete it (or make
  it a plain generator function if it's meant as debugging API).
- **`stripper._qualnames`**: the `in_function` parameter is computed and
  threaded through but never used — drop it.
- **`_STUB_HELPER` is always prepended**, even when `stubbed == 0`, adding
  noise and shifting every traceback line number by 6. Prepend only when at
  least one stub was emitted, and note the line-shift in a comment.
- **`__pycell_stub__` name collision**: a module that defines its own
  `__pycell_stub__` (unlikely but possible) would break; cheap to guard by
  parsing for the name first or using a more collision-proof injection.
- **`BundleReport.summary()`** never reports `skipped_stdlib`, so
  `--include-stdlib` has no visible effect in the summary. Add a line.
- **`build_bundle`**: `os.path.dirname(os.path.abspath(output_path)) or "."`
  — the `or "."` is dead code since an abspath always has a dirname.
- **`TraceResult.live_in_file`** rescans the whole live set per file
  (O(files × live)). Fine today; an index by filename is a two-line fix if
  bundles grow.
- **CLI**: no way to pass arguments to the traced workload
  (`trace_script(path, argv=...)` exists but is unreachable from the CLI),
  and no `--exclude` passthrough for `extra_excludes`. Both are one-liner
  additions to `argparse`.

## 4. Tests

- `tests/test_roundtrip.py` builds the bundle **twice** (once per test).
  Build once at module scope or in a cached fixture; the subprocess build is
  the slowest part of the suite.
- `open(out).read()` leaks a file handle and relies on default encoding —
  use a context manager with `encoding="utf-8"`.
- The clean-run env `{"PATH": ...}` works on Linux but breaks on Windows
  (needs `SYSTEMROOT`) — fine for now, worth a comment.
- Missing regression coverage for the interesting cases: decorated functions
  (§1.1 — would have caught the critical bug), a class with live + dead
  methods, nested functions, and a bundled module that reads `__file__`
  (§1.2).

## 5. Packaging / docs

- `pyproject.toml` is minimal but correct (`requires-python >= 3.11` matches
  the `co_qualname` reliance; the `getattr` fallback in `code_key` is then
  dead but harmless). Consider adding `authors`, `urls`, and classifiers
  before publishing anywhere.
- README is genuinely good — honest about the contract and limitations. Add
  §1.1's decorator caveat *until it is fixed*, plus the pre-trace-import
  (§1.3) and thread (§2.4) caveats to "Known limitations".
- `.gitignore` entry `/tmp/` only ignores a repo-root `tmp/` directory —
  harmless, but likely intended as scratch-output ignore; rename or drop.

## 6. Suggested priority

1. Fix decorator line matching (§1.1) + regression test — without this the
   tool fails on nearly any real dependency.
2. Set `__file__`/origin on bundled modules (§1.2).
3. Warn on baseline-excluded live modules (§1.3) and on an importable entry
   (§1.4).
4. Swap `marshal` for `json` in the bundle payload (§2.2); move the external
   scan into `TraceResult` (§2.1).
5. Cleanups from §3 and the missing tests from §4.

---

# Part 2: review of v2 (v0.2.0)

Scope: the delta between the v1 import and the second archive. Verified on
Python 3.11.15: the extended roundtrip suite passes (mathy demo + a real
`python-dateutil` bundle run under `python -S`), and both Part 1 repro cases
were re-run against v2.

**Overall verdict:** a strong iteration. The critical Part 1 bug is fixed
correctly, a second v1 bug (which Part 1 *missed* — credit where due) was
found and fixed via real-world testing, and the two new features
(`--trace-pytest`, package-complete mode) are well-designed and move the tool
from toy to plausibly useful. The main new risk is that the pytest path
introduces several **silent exclusion heuristics** that can drop genuine
application dependencies without any warning.

## 7. What changed

- **Fix:** decorator line-number mismatch (Part 1 §1.1).
- **Fix:** stub helper no longer breaks modules using `from __future__
  import` (a v1 bug Part 1 did not catch — the helper was blindly prepended
  before the docstring/future imports, a guaranteed `SyntaxError`; now it is
  AST-inserted after them).
- **Feature:** `trace_pytest()` / `--trace-pytest` — trace a pytest session;
  pytest is imported before the baseline snapshot so it self-excludes;
  refuses to bundle from a failing test run (good hard-fail choice).
- **Feature:** package-complete mode (default on) — never-imported sibling
  `.py` files of embedded packages are bundled fully stubbed, so lazy
  intra-package imports don't `ModuleNotFoundError`.
- **CLI:** `--exclude`, `--no-package-complete` flags (addresses part of
  Part 1 §3).
- **Tests:** refactored into shared helpers; new real-world dateutil test
  runs the bundle under `python -S` so leakage from site-packages is
  impossible — a genuinely convincing isolation check.
- **Docs:** README updated accurately; new `startfromhere.md` continuation
  guide; new `examples/dateutil_app`; version bump to 0.2.0 with `dev`
  extras.

## 8. Verification of the fixes

- **§1.1 decorator stubbing — FIXED, verified.** The exact Part 1 repro (a
  library with `@deco` + a `functools.wraps` wrapper) now bundles with
  `3 kept / 0 stubbed` and the bundle prints the right result.
- **`__future__` helper bug — FIXED, verified** with a library whose
  `__init__.py` starts with `from __future__ import annotations`.
- Full suite: `roundtrip OK`, including 19 embedded modules / 75 of 378
  functions kept for the dateutil bundle.

## 9. New findings in v2

### 9.1 `TEST_INFRA_EXCLUDES` can silently drop real app dependencies — HIGH

In pytest mode the CLI unconditionally excludes `pygments`, `py`, `tomli`,
`exceptiongroup`, etc. from the bundle. These are real runtime dependencies
of real applications (a CLI that syntax-highlights output genuinely imports
`pygments`). If the app needs one of them, the bundle builds cleanly and then
dies with `ModuleNotFoundError` on the target. The baseline mechanism already
excludes whatever pytest imported *before* tracing, so this list is mostly
belt-and-braces — but when it does fire on an app dependency it is silent.

**Fix:** warn (or error) when an excluded module contains live functions that
were called from non-test code; at minimum print the exclusion in the build
summary so the user can react with `--include`-style overrides.

### 9.2 Test-module heuristic is silent — MEDIUM

`_looks_like_test_module` drops anything whose top-level name looks test-ish
(`test_*`, `tests`, `conftest`, `*_test`). Reasonable, but an application
module legitimately named e.g. `tests` (it happens) vanishes without a trace:
`report.skipped_tests` is collected and **never printed** — `summary()` still
shows neither `skipped_stdlib` (Part 1 §3, unaddressed) nor the new
`skipped_tests`. One extra summary line each would make both heuristics
transparent.

### 9.3 `TEST_INFRA_EXCLUDES` coupling lives in the CLI — MEDIUM

`trace_pytest()` is public API (`pycell.trace_pytest`), but the test-infra
excludes are only applied inside the CLI's `_build`. A programmatic caller
doing `build_bundle(entry, trace_pytest(...), out)` gets pytest plugins
bundled. Either apply the excludes inside `trace_pytest` (tag the
`TraceResult`) or inside `build_bundle`, not in the argument-parsing layer.

### 9.4 Decorator fix is CPython-version-sensitive — MEDIUM

The fix assumes `co_firstlineno` equals the *first decorator's* line. That is
true on 3.11 (verified) but it is an implementation detail that has shifted
across CPython versions before. Cheap hardening: accept a match on **either**
the decorator line or the `def` line. Also: there is no *explicit* regression
test for the decorator case — it is only covered implicitly via dateutil, and
that test soft-skips when pytest/dateutil aren't installed, so the one test
guarding the former critical bug can silently not run. Add a small dedicated
fixture (a decorated live function in the mathy demo would do).

### 9.5 Package-complete mode: remaining sharp edges — LOW/informational

The implementation is careful (nested subpackages handled, `__pycache__`
pruned, unparseable files skipped, dedup via `seen_files`), but worth
documenting:

- Sibling modules' **module-level code still executes** on lazy import —
  import-time side effects are preserved, and their own `import` statements
  may reference third-party modules that were never traced and are therefore
  *not* in the bundle → `ModuleNotFoundError` anyway, one level deeper.
- `os.walk` descends into subdirectories that are **not packages** (no
  `__init__.py`), embedding e.g. `pkg.scripts.helper` under a dotted name
  that could never be imported normally. Harmless bloat, but skipping dirs
  without `__init__.py` would be more faithful.
- Fully-stubbed siblings inflate `functions stubbed` in the summary,
  making the kept/stubbed ratio look more aggressive than the trace-driven
  stripping actually was; consider reporting them separately.

### 9.6 Smaller v2 items

- `--trace` and `--trace-pytest` given together: `--trace-pytest` silently
  wins. Make them mutually exclusive in argparse
  (`add_mutually_exclusive_group`).
- The dateutil test's dependency check `return`s on missing deps; under
  pytest that counts as a *pass*, not a skip — use
  `pytest.importorskip`/`pytest.skip` when running under pytest so the
  suite's green can't mask a skipped real-world test.
- `tests/test_roundtrip.py` still builds the mathy bundle twice and still
  uses bare `open(out).read()` (Part 1 §4, unaddressed).
- `startfromhere.md` §7 (session/infrastructure notes) is already stale: it
  says `seppyr/pycell` is not in scope and names branch
  `claude/loving-fermat-b3mpsb`; the current session is scoped to the repo
  and works on `claude/upload-tar-gz-files-zwc1oc`. Update or trim §7 so the
  "durable context" file doesn't mislead the next session.

## 10. Status of Part 1 findings

| Finding | Status in v2 |
| --- | --- |
| §1.1 decorated functions stubbed (critical) | **Fixed & verified** |
| (unlisted v1 bug) stub helper vs `__future__` | **Fixed & verified** |
| §1.2 no `__file__`/origin on bundled modules | Open — now documented in README/roadmap |
| §1.3 pre-trace imports silently dropped | Open — now *deliberately leveraged* by `trace_pytest`, which is elegant, but the silent-drop risk for app deps remains (see §9.1) |
| §1.4 entry not importable as a module | Open |
| §2.1 `build_bundle` reads global `sys.modules` | Open (slightly more pressing now that programmatic `trace_pytest` exists) |
| §2.2 `marshal` version coupling | Open |
| §2.4 pre-existing threads invisible | Open |
| §3 `iter_live` dead code | Open |
| §3 `_qualnames` unused `in_function` | Open |
| §3 helper always inserted | Open (but now harmless syntactically) |
| §3 `summary()` omits skipped categories | Open — and now also omits `skipped_tests` |
| §3 CLI `--exclude` missing | **Fixed** |
| §4 duplicate builds / unclosed handles in tests | Open |
| §4 decorator regression test | Partially — implicit via dateutil only (see §9.4) |

## 11. Suggested priority for v3

1. Make every silent exclusion loud (§9.1, §9.2): summary lines for
   `skipped_stdlib`/`skipped_tests`, warning when an exclude had live
   functions.
2. Explicit decorator regression test + dual-line matching (§9.4).
3. Move `TEST_INFRA_EXCLUDES` out of the CLI layer (§9.3).
4. Then continue with the still-open Part 1 items in their original order
   (§1.2 `__file__`, §1.3 warning, §1.4, §2.1, §2.2) — the
   `startfromhere.md` roadmap already tracks most of these.

---

# Part 3: resolution log (v0.3.0)

Implemented in the §11 priority order; every item verified by the extended
roundtrip suite (5 tests, including two new regression tests) plus a manual
check that the pre-trace-import warning fires.

| Finding | Resolution |
| --- | --- |
| §9.1 excludes can silently drop app deps | Summary line `excluded despite live calls: ...` names every excluded package whose functions ran during the trace |
| §9.2 test-module heuristic silent | `skipped test mods` and `skipped stdlib` summary lines added |
| §9.3 excludes coupled to CLI | `trace_pytest()` tags `TraceResult.from_pytest`; `build_bundle` applies `TEST_INFRA_EXCLUDES` itself |
| §9.4 decorator fix version-sensitive, untested | Stripper matches decorator line *or* `def` line; explicit always-running regression test added |
| §9.5 package-complete sharp edges | Non-package subdirs no longer descended into; siblings reported separately (`+N package-complete stubs`); limitations documented |
| §9.6 CLI flag conflict / soft-skip / stale docs | `--trace`/`--trace-pytest` mutually exclusive; dateutil test uses `pytest.skip` under pytest; `startfromhere.md` §7 rewritten |
| §1.2 no `__file__` on bundled modules | Spec `origin` and `module.__file__` set to `<pycell:mod>`, covered by regression test |
| §1.3 pre-trace imports silently dropped | Tracer records `baseline_files`; bundler WARNs with the module name and a fix hint (verified manually) |
| §1.4 entry not importable as module | Entry also embedded under its module name when the trace imported it; new roundtrip test |
| §2.1 `build_bundle` reads `sys.modules` | External detection now uses `TraceResult.nonpy_modules`, captured by the tracer |
| §2.2 `marshal` version coupling | Bundle payload switched to `json` |
| §2.4 pre-existing threads invisible | Documented in README limitations |
| §3 `iter_live` dead code / unused `in_function` / helper always inserted / dead `makedirs` branch | All removed/fixed |
| §3 `summary()` omits skipped categories | Fixed (see §9.1/§9.2 rows) |
| §4 duplicate builds / unclosed handles | Builds cached per argument set; all reads context-managed |

Additional hardening found during implementation: pycell's own frames (the
`Tracer.__exit__` call event fires before the profiler is removed) are now
filtered from the live set, and `_distutils_hack`-style `.pth` bootstrap
hooks are exempt from the unbundled-live warning.

Still open (unchanged from the roadmap): data-file embedding,
`inspect.getsource` fidelity, C-extension preflight strategy, multi-run trace
merging, stub telemetry mode, `--include-stdlib` testing, CI.
