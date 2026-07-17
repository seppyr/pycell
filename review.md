# Code review — pycell v1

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
