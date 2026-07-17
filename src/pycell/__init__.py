"""pycell -- trace-guided tree-shaking + single-file bundling for Python.

Pipeline:

1. **trace**   -- run a workload (ideally a 100%-coverage test suite) under a
   profiler to learn which functions are actually called.
2. **strip**   -- replace the body of every never-called function with a stub.
3. **bundle**  -- embed the stripped sources in one self-contained ``.py`` with
   an in-memory import hook, and run the entry module as ``__main__``.
"""

from .bundler import BundleReport, build_bundle
from .stripper import StripResult, strip_source
from .tracer import TraceResult, Tracer, trace_module, trace_pytest, trace_script

__all__ = [
    "Tracer",
    "TraceResult",
    "trace_script",
    "trace_module",
    "trace_pytest",
    "strip_source",
    "StripResult",
    "build_bundle",
    "BundleReport",
]

__version__ = "0.2.0"
