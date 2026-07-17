"""Turn a traced + stripped program into a single self-contained ``.py`` file.

The emitted bundle embeds the (stripped) source of every bundled module as a
compressed blob, installs an in-memory ``MetaPathFinder`` that serves those
sources, and then executes the entry module as ``__main__``. No external files,
no pickle/dill -- just source plus a ~30 line import hook.

Only *pure-Python* dependencies are embeddable. Modules backed by C extensions
(``.so``/``.pyd``) and standard-library modules are intentionally left out: the
target interpreter is expected to provide them. They are reported back to the
caller so the limitation is explicit rather than silent.

Package-complete mode (default on): for every embedded package we also embed
its sibling ``.py`` files that were *not* imported during the trace, with every
function stubbed. This keeps lazy intra-package imports (``from . import x``
inside a rarely-taken branch) from crashing with ``ModuleNotFoundError`` -- they
import fine and only fail if a stripped function is actually called.
"""

from __future__ import annotations

import base64
import marshal
import os
import sys
import zlib
from dataclasses import dataclass, field

from .stripper import strip_source
from .tracer import TraceResult


@dataclass
class BundleReport:
    modules: list[str] = field(default_factory=list)
    kept: int = 0
    stubbed: int = 0
    external: list[str] = field(default_factory=list)  # needed but not embeddable
    skipped_stdlib: list[str] = field(default_factory=list)
    skipped_tests: list[str] = field(default_factory=list)
    output_path: str = ""
    size_bytes: int = 0

    def summary(self) -> str:
        return (
            f"bundle: {self.output_path} ({self.size_bytes:,} bytes)\n"
            f"  embedded modules : {len(self.modules)}\n"
            f"  functions kept   : {self.kept}\n"
            f"  functions stubbed: {self.stubbed}\n"
            f"  external (rely on target): {', '.join(self.external) or 'none'}\n"
        )


_RUNTIME = '''\
# --- pycell bundle: self-contained, generated -------------------------------
import sys, zlib, base64, marshal, importlib.abc, importlib.util

_PYCELL_BLOB = {blob!r}
_PYCELL_SOURCES = marshal.loads(zlib.decompress(base64.b64decode(_PYCELL_BLOB)))


class _PycellFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path=None, target=None):
        if name not in _PYCELL_SOURCES:
            return None
        is_pkg = _PYCELL_SOURCES[name][1]
        return importlib.util.spec_from_loader(name, self, is_package=is_pkg)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        source, is_pkg = _PYCELL_SOURCES[module.__name__]
        if is_pkg:
            module.__path__ = []
        code = compile(source, "<pycell:%s>" % module.__name__, "exec")
        exec(code, module.__dict__)


sys.meta_path.insert(0, _PycellFinder())

_PYCELL_ENTRY = {entry!r}
if __name__ == "__main__":
    _g = {{"__name__": "__main__", "__file__": "<pycell:entry>"}}
    exec(compile(_PYCELL_ENTRY, "<pycell:entry>", "exec"), _g)
'''


def _is_stdlib(modname: str, filename: str) -> bool:
    top = modname.split(".")[0]
    if top in getattr(sys, "stdlib_module_names", ()):
        return True
    # Fallback: anything living under the interpreter's stdlib dir but not in
    # site-packages is treated as stdlib.
    norm = os.path.abspath(filename)
    if "site-packages" in norm or "dist-packages" in norm:
        return False
    std_root = os.path.dirname(os.__file__)
    return norm.startswith(std_root)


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
#: trace but must never be bundled as program dependencies.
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
    entry_abs = os.path.abspath(entry_path)

    for filename, modname in sorted(trace.files_to_modules.items()):
        if filename == entry_abs:
            continue  # the entry is embedded separately, run as __main__
        top = modname.split(".")[0]
        if top in excludes:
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

    if package_complete:
        _complete_packages(sources, embedded_files, report)

    # Record C-extension / non-.py dependencies that we could not embed.
    for name, module in sys.modules.items():
        file = getattr(module, "__file__", None)
        top = name.split(".")[0]
        if top in excludes or top in getattr(sys, "stdlib_module_names", ()):
            continue
        if file and not file.endswith(".py") and name not in sources:
            report.external.append(name)

    # Strip the entry script itself, then embed it as the __main__ payload.
    with open(entry_abs, "r", encoding="utf-8") as fh:
        entry_raw = fh.read()
    entry_stripped = strip_source(entry_raw, trace.live_in_file(entry_abs))
    report.kept += entry_stripped.kept
    report.stubbed += entry_stripped.stubbed

    blob = base64.b64encode(
        zlib.compress(marshal.dumps(sources), 9)
    ).decode("ascii")
    bundle = _RUNTIME.format(blob=blob, entry=entry_stripped.source)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as fh:
        fh.write(bundle)
    report.size_bytes = os.path.getsize(output_path)
    report.external = sorted(set(report.external))
    return report


def _complete_packages(
    sources: dict[str, tuple[str, bool]],
    embedded_files: dict[str, str],
    report: BundleReport,
) -> None:
    """Embed never-imported sibling files of bundled packages, fully stubbed."""
    seen_files = {os.path.abspath(f) for f in embedded_files.values()}
    for pkg_name, filename in list(embedded_files.items()):
        if os.path.basename(filename) != "__init__.py":
            continue
        pkg_dir = os.path.dirname(os.path.abspath(filename))
        for root, dirs, files in os.walk(pkg_dir):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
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
                report.modules.append(sub)
                report.stubbed += stripped.stubbed
