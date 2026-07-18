"""Turn a traced + stripped program into a single self-contained ``.py`` file.

The emitted bundle embeds the (stripped) source of every bundled module as a
compressed blob, installs an in-memory ``MetaPathFinder`` that serves those
sources, and then executes the entry module as ``__main__``. No external files,
no pickle/dill -- just source plus a ~30 line import hook.

Only *pure-Python* dependencies are embeddable. Modules backed by C extensions
(``.so``/``.pyd``) and standard-library modules are intentionally left out: the
target interpreter is expected to provide them. They are reported back to the
caller so the limitation is explicit rather than silent -- the summary lists
every category of module that was skipped, and warns when live code could not
be bundled.

Package-complete mode (default on): for every embedded package we also embed
its sibling ``.py`` files that were *not* imported during the trace, with every
function stubbed. This keeps lazy intra-package imports (``from . import x``
inside a rarely-taken branch) from crashing with ``ModuleNotFoundError`` -- they
import fine and only fail if a stripped function is actually called.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import zlib
from dataclasses import dataclass, field

from .stripper import strip_source
from .tracer import TraceResult


def _fmt_names(names: list[str], limit: int = 6) -> str:
    if not names:
        return "none"
    shown = sorted(set(names))
    if len(shown) > limit:
        return ", ".join(shown[:limit]) + f", ... +{len(shown) - limit} more"
    return ", ".join(shown)


@dataclass
class BundleReport:
    modules: list[str] = field(default_factory=list)
    kept: int = 0
    stubbed: int = 0
    #: Package-complete siblings, reported separately from traced modules so
    #: the kept/stubbed ratio of the actual stripping stays meaningful.
    sibling_modules: list[str] = field(default_factory=list)
    stubbed_siblings: int = 0
    external: list[str] = field(default_factory=list)  # needed but not embeddable
    skipped_stdlib: list[str] = field(default_factory=list)
    skipped_tests: list[str] = field(default_factory=list)
    #: Top-level names that were excluded even though their functions ran
    #: during the trace -- if the program needs one at runtime it is missing.
    excluded_traced: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    output_path: str = ""
    size_bytes: int = 0

    def summary(self) -> str:
        lines = [
            f"bundle: {self.output_path} ({self.size_bytes:,} bytes)",
            f"  embedded modules  : {len(self.modules)}"
            + (
                f" (+{len(self.sibling_modules)} package-complete stubs)"
                if self.sibling_modules
                else ""
            ),
            f"  functions kept    : {self.kept}",
            f"  functions stubbed : {self.stubbed}"
            + (
                f" (+{self.stubbed_siblings} in package-complete stubs)"
                if self.stubbed_siblings
                else ""
            ),
            f"  skipped stdlib    : {_fmt_names(self.skipped_stdlib)}",
            f"  skipped test mods : {_fmt_names(self.skipped_tests)}",
            f"  external (target) : {_fmt_names(self.external)}",
        ]
        if self.excluded_traced:
            lines.append(
                "  excluded despite live calls: "
                + _fmt_names(self.excluded_traced)
                + "  (verify these are not runtime dependencies)"
            )
        for warning in self.warnings:
            lines.append(f"  WARNING: {warning}")
        return "\n".join(lines) + "\n"


_RUNTIME = '''\
# --- pycell bundle: self-contained, generated -------------------------------
import sys, zlib, base64, json, importlib.abc, importlib.util

_PYCELL_BLOB = {blob!r}
_PYCELL_SOURCES = json.loads(
    zlib.decompress(base64.b64decode(_PYCELL_BLOB)).decode("utf-8")
)


class _PycellFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path=None, target=None):
        if name not in _PYCELL_SOURCES:
            return None
        is_pkg = _PYCELL_SOURCES[name][1]
        return importlib.util.spec_from_loader(
            name, self, origin="<pycell:%s>" % name, is_package=is_pkg
        )

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        source, is_pkg = _PYCELL_SOURCES[module.__name__]
        module.__file__ = "<pycell:%s>" % module.__name__
        if is_pkg:
            module.__path__ = []
        code = compile(source, module.__file__, "exec")
        exec(code, module.__dict__)


sys.meta_path.insert(0, _PycellFinder())

_PYCELL_ENTRY = {entry!r}
if __name__ == "__main__":
    _g = {{"__name__": "__main__", "__file__": "<pycell:entry>"}}
    exec(compile(_PYCELL_ENTRY, "<pycell:entry>", "exec"), _g)
'''


def _is_stdlib_path(filename: str) -> bool:
    """Path-only stdlib heuristic (for files with no known module name)."""
    norm = os.path.abspath(filename)
    if "site-packages" in norm or "dist-packages" in norm:
        return False
    return norm.startswith(os.path.dirname(os.__file__))


def _is_stdlib(modname: str, filename: str) -> bool:
    top = modname.split(".")[0]
    if top in getattr(sys, "stdlib_module_names", ()):
        return True
    return _is_stdlib_path(filename)


def _looks_like_test_module(modname: str) -> bool:
    """Heuristic: modules that belong to the trace harness, not the program."""
    parts = modname.split(".")
    top = parts[0]
    return (
        top.startswith("test_")
        or top.endswith("_test")
        or top in ("tests", "conftest")
        or "conftest" in parts
    )


#: Test-infrastructure packages that may get imported during a pytest-driven
#: trace but must never be bundled as program dependencies. Applied
#: automatically by :func:`build_bundle` when the trace came from
#: :func:`pycell.tracer.trace_pytest`; the summary reports any of them that
#: actually ran during the trace so a genuine runtime dependency (an app that
#: really uses ``pygments``, say) does not vanish silently.
TEST_INFRA_EXCLUDES = (
    "pytest",
    "_pytest",
    "pluggy",
    "iniconfig",
    "pygments",
    "py",
    "exceptiongroup",
    "tomli",
)


def build_bundle(
    entry_path: str,
    trace: TraceResult,
    output_path: str,
    *,
    include_stdlib: bool = False,
    package_complete: bool = True,
    extra_excludes: tuple[str, ...] = (),
) -> BundleReport:
    report = BundleReport(output_path=output_path)
    sources: dict[str, tuple[str, bool]] = {}
    embedded_files: dict[str, str] = {}  # modname -> abs filename
    excludes = {"pycell", *extra_excludes}
    if trace.from_pytest:
        excludes |= set(TEST_INFRA_EXCLUDES)
    entry_abs = os.path.abspath(entry_path)
    excluded_traced: set[str] = set()

    for filename, modname in sorted(trace.files_to_modules.items()):
        if filename == entry_abs:
            continue  # the entry is embedded separately, run as __main__
        top = modname.split(".")[0]
        if top in excludes:
            if trace.live_in_file(filename):
                excluded_traced.add(top)
            continue
        if _looks_like_test_module(modname):
            report.skipped_tests.append(modname)
            continue
        if not include_stdlib and _is_stdlib(modname, filename):
            report.skipped_stdlib.append(modname)
            continue
        try:
            with open(filename, "r", encoding="utf-8") as fh:
                raw = fh.read()
        except (OSError, UnicodeDecodeError):
            report.external.append(modname)
            continue
        stripped = strip_source(raw, trace.live_in_file(filename))
        is_pkg = os.path.basename(filename) == "__init__.py"
        sources[modname] = (stripped.source, is_pkg)
        embedded_files[modname] = filename
        report.modules.append(modname)
        report.kept += stripped.kept
        report.stubbed += stripped.stubbed

    embedded_paths = {os.path.abspath(f) for f in embedded_files.values()}
    if package_complete:
        embedded_paths |= _complete_packages(sources, embedded_files, report)

    # Non-.py-backed modules imported during the trace (C extensions etc.)
    # cannot be embedded; the target interpreter must provide them.
    for name in trace.nonpy_modules:
        top = name.split(".")[0]
        if top in excludes or top in getattr(sys, "stdlib_module_names", ()):
            continue
        if name not in sources:
            report.external.append(name)

    # Live functions in files we could not attribute to any traced module are
    # a red flag: usually the module was imported before tracing started and
    # therefore is NOT in the bundle.
    known_files = set(trace.files_to_modules) | {entry_abs} | embedded_paths
    _warn_unbundled_live(trace, known_files, excludes, excluded_traced, report)
    report.excluded_traced = sorted(excluded_traced)

    # Strip the entry script itself, then embed it as the __main__ payload.
    with open(entry_abs, "r", encoding="utf-8") as fh:
        entry_raw = fh.read()
    entry_stripped = strip_source(entry_raw, trace.live_in_file(entry_abs))
    report.kept += entry_stripped.kept
    report.stubbed += entry_stripped.stubbed

    # If the entry was also imported as a module during the trace (its own
    # tests typically do `import app`), embed it under that name too so the
    # bundle can serve `import app` at runtime.
    entry_modname = trace.files_to_modules.get(entry_abs)
    if entry_modname and entry_modname not in sources:
        sources[entry_modname] = (entry_stripped.source, False)
        report.modules.append(entry_modname)

    blob = base64.b64encode(
        zlib.compress(json.dumps(sources).encode("utf-8"), 9)
    ).decode("ascii")
    bundle = _RUNTIME.format(blob=blob, entry=entry_stripped.source)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as fh:
        fh.write(bundle)
    report.size_bytes = os.path.getsize(output_path)
    report.external = sorted(set(report.external))
    return report


#: Import-machinery hooks that run during any traced import but are pure
#: interpreter-bootstrap noise, never program dependencies.
_BOOTSTRAP_NOISE = ("_distutils_hack", "sitecustomize", "usercustomize")


def _warn_unbundled_live(
    trace: TraceResult,
    known_files: set[str],
    excludes: set[str],
    excluded_traced: set[str],
    report: BundleReport,
) -> None:
    stdlib_names = getattr(sys, "stdlib_module_names", ())
    counts: dict[str, tuple[str | None, int]] = {}
    for filename, _line, _qual in trace.live:
        if filename in known_files or not filename.endswith(".py"):
            continue
        if filename == trace.workload_file or _is_stdlib_path(filename):
            continue
        modname = trace.baseline_files.get(filename)
        if modname:
            top = modname.split(".")[0]
            if top in stdlib_names or top in _BOOTSTRAP_NOISE:
                continue
            if top in excludes:
                excluded_traced.add(top)
                continue
        else:
            stem = os.path.basename(filename)[:-3]
            if _looks_like_test_module(stem):
                continue  # the trace harness itself
        prev = counts.get(filename, (modname, 0))
        counts[filename] = (modname, prev[1] + 1)

    for filename, (modname, n) in sorted(counts.items()):
        what = f"module {modname!r}" if modname else f"file {filename!r}"
        report.warnings.append(
            f"{n} live function(s) in {what} are NOT in the bundle -- the "
            "module was imported before tracing started; import it inside "
            "the traced workload (or bundle from a fresh process)"
        )


def _complete_packages(
    sources: dict[str, tuple[str, bool]],
    embedded_files: dict[str, str],
    report: BundleReport,
) -> set[str]:
    """Embed never-imported sibling files of bundled packages, fully stubbed.

    Returns the set of absolute file paths now represented in the bundle.
    """
    seen_files = {os.path.abspath(f) for f in embedded_files.values()}
    for pkg_name, filename in list(embedded_files.items()):
        if os.path.basename(filename) != "__init__.py":
            continue
        pkg_dir = os.path.dirname(os.path.abspath(filename))
        for root, dirs, files in os.walk(pkg_dir):
            # Only descend into real subpackages: a data/scripts directory
            # without __init__.py has no importable dotted name.
            dirs[:] = [
                d
                for d in dirs
                if d != "__pycache__"
                and os.path.isfile(os.path.join(root, d, "__init__.py"))
            ]
            for fname in sorted(files):
                if not fname.endswith(".py"):
                    continue
                path = os.path.abspath(os.path.join(root, fname))
                if path in seen_files:
                    continue
                rel = os.path.relpath(path, pkg_dir)
                parts = rel[:-3].split(os.sep)
                is_pkg = parts[-1] == "__init__"
                if is_pkg:
                    parts = parts[:-1]
                sub = ".".join([pkg_name, *parts]) if parts else pkg_name
                if sub in sources:
                    continue
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        raw = fh.read()
                    stripped = strip_source(raw, set())  # nothing live: all stubs
                except (OSError, UnicodeDecodeError, SyntaxError):
                    continue
                sources[sub] = (stripped.source, is_pkg)
                seen_files.add(path)
                report.sibling_modules.append(sub)
                report.stubbed_siblings += stripped.stubbed
    return seen_files
