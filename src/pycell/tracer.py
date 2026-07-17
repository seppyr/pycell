"""Record which Python functions actually execute while a workload runs.

The tracer installs ``sys.setprofile`` (and the threading variant) and records,
for every Python ``call`` event, a stable identity for the function's code
object: ``(absolute_filename, first_line_no, qualified_name)``.

We deliberately work at *function granularity*. A function that is entered even
once is considered "live" and is kept verbatim by the bundler; everything else
becomes a stub. Observing calls -- rather than statically analysing the code --
is what lets us tree-shake an otherwise hopelessly dynamic language.
"""

from __future__ import annotations

import os
import runpy
import sys
import threading
from dataclasses import dataclass, field
from types import CodeType
from typing import Iterator


def code_key(code: CodeType) -> tuple[str, int, str]:
    """Stable identity for a code object across processes/runs.

    ``co_qualname`` (Python 3.11+) disambiguates methods, nested functions and
    ``<locals>`` closures that would otherwise collide on ``co_name``.
    """
    filename = os.path.abspath(code.co_filename)
    qualname = getattr(code, "co_qualname", code.co_name)
    return (filename, code.co_firstlineno, qualname)


@dataclass
class TraceResult:
    """The set of live function identities observed during a run."""

    live: set[tuple[str, int, str]] = field(default_factory=set)
    #: Maps absolute filename -> module name, for every module imported during
    #: the traced run (captured from ``sys.modules`` afterwards).
    files_to_modules: dict[str, str] = field(default_factory=dict)

    def is_live(self, code: CodeType) -> bool:
        return code_key(code) in self.live

    def live_in_file(self, filename: str) -> set[tuple[int, str]]:
        target = os.path.abspath(filename)
        return {(line, name) for (f, line, name) in self.live if f == target}


class Tracer:
    """Context manager that records live function identities."""

    def __init__(self) -> None:
        self.result = TraceResult()
        self._baseline: set[str] = set()

    def _profile(self, frame, event, arg):  # noqa: ANN001 - profiler signature
        # 'call' fires on entry to a Python function; 'c_call' covers builtins
        # and C functions, which we cannot strip anyway, so we ignore them.
        if event == "call":
            self.result.live.add(code_key(frame.f_code))

    def __enter__(self) -> "Tracer":
        # Anything already imported (interpreter/site bootstrap, pycell itself,
        # setuptools .pth hooks like _distutils_hack) is the target's problem,
        # not ours. We only bundle modules pulled in *during* the traced run.
        self._baseline = set(sys.modules)
        sys.setprofile(self._profile)
        threading.setprofile(self._profile)
        return self

    def __exit__(self, *exc) -> None:
        sys.setprofile(None)
        threading.setprofile(None)
        self._snapshot_modules()

    def _snapshot_modules(self) -> None:
        for name, module in list(sys.modules.items()):
            if name in self._baseline or name == "__main__":
                continue  # bootstrap noise, or the trace harness itself
            file = getattr(module, "__file__", None)
            if file and file.endswith(".py"):
                self.result.files_to_modules[os.path.abspath(file)] = name


def trace_script(path: str, argv: list[str] | None = None) -> TraceResult:
    """Run ``path`` as ``__main__`` under the profiler and return live set."""
    old_argv = sys.argv
    sys.argv = [path, *(argv or [])]
    tracer = Tracer()
    try:
        with tracer:
            runpy.run_path(path, run_name="__main__")
    finally:
        sys.argv = old_argv
    return tracer.result


def trace_module(module: str, argv: list[str] | None = None) -> TraceResult:
    """Run ``python -m module`` equivalent under the profiler."""
    old_argv = sys.argv
    sys.argv = [module, *(argv or [])]
    tracer = Tracer()
    try:
        with tracer:
            runpy.run_module(module, run_name="__main__", alter_sys=True)
    finally:
        sys.argv = old_argv
    return tracer.result


def trace_pytest(pytest_args: list[str]) -> TraceResult:
    """Run a pytest session under the profiler and return the live set.

    pytest is imported *before* the tracer starts, so pytest itself and its
    plugin machinery land in the baseline and are not treated as dependencies
    of the traced program.
    """
    import pytest  # noqa: PLC0415 - deliberate: must precede the baseline

    tracer = Tracer()
    with tracer:
        exit_code = pytest.main(list(pytest_args))
    if exit_code != 0:
        raise RuntimeError(
            f"pycell: pytest workload failed (exit code {exit_code}); "
            "refusing to bundle from a failing trace"
        )
    return tracer.result


@dataclass
class iter_live:  # noqa: N801 - kept as a tiny helper, lowercase by intent
    """Iterate live identities grouped by file (convenience for debugging)."""

    result: TraceResult

    def __iter__(self) -> Iterator[tuple[str, int, str]]:
        return iter(sorted(self.result.live))
