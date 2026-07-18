"""Replace the body of every *unused* function with a stub.

Given a source file and the set of ``(first_line, qualname)`` pairs that were
observed live during tracing, we parse the module, walk every function
definition, and -- for any function never entered -- swap its body for a stub
that raises :class:`RuntimeError` if it is ever called.

Design choices that keep this safe:

* **Module- and class-level code is never touched.** It runs at import time, so
  it is effectively always "live" and we must preserve it verbatim (decorators,
  default arguments, class attributes, dataclass fields, ...).
* **We match on AST line number + qualified name**, the same identity the tracer
  records, so the two halves agree exactly.
* **Signatures are preserved.** Only the body is replaced, so introspection,
  decorators and ``functools.wraps`` still see a real function object.
"""

from __future__ import annotations

import ast


class StripResult:
    def __init__(self, source: str, kept: int, stubbed: int) -> None:
        self.source = source
        self.kept = kept
        self.stubbed = stubbed


def _qualnames(tree: ast.AST) -> dict[ast.AST, str]:
    """Compute a co_qualname-compatible qualified name for each function node."""
    names: dict[ast.AST, str] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}{child.name}"
                names[child] = qual
                # Nested defs live under "<locals>" to match CPython.
                visit(child, f"{qual}.<locals>.")
            elif isinstance(child, ast.ClassDef):
                qual = f"{prefix}{child.name}"
                # Class bodies do not introduce a "<locals>" segment.
                visit(child, f"{qual}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return names


def _stub_body(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.stmt]:
    qual = node.name
    new_body: list[ast.stmt] = []
    # Preserve a leading docstring if present, so help() still reads sensibly.
    if (
        node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    ):
        new_body.append(node.body[0])
    new_body.append(
        ast.Raise(
            exc=ast.Call(
                func=ast.Name(id="__pycell_stub__", ctx=ast.Load()),
                args=[ast.Constant(value=qual)],
                keywords=[],
            ),
            cause=None,
        )
    )
    return new_body


_STUB_HELPER = (
    "def __pycell_stub__(name):\n"
    "    raise RuntimeError(\n"
    "        'pycell: function %r was stripped because it was never called '\n"
    "        'during the traced run; the bundle does not include its body' % name\n"
    "    )\n"
)


class _Stripper(ast.NodeTransformer):
    def __init__(self, live: set[tuple[int, str]], qualnames: dict[ast.AST, str]):
        self.live = live
        self.qualnames = qualnames
        self.kept = 0
        self.stubbed = 0

    def _process(self, node):  # noqa: ANN001
        self.generic_visit(node)  # descend first (handle nested defs)
        qual = self.qualnames.get(node, node.name)
        # On current CPython, co_firstlineno of a decorated function points at
        # the first decorator line, not the `def` line -- but that has shifted
        # between versions before, so accept a trace match on either line.
        candidates = {node.lineno}
        if node.decorator_list:
            candidates.add(min(d.lineno for d in node.decorator_list))
        if any((lineno, qual) in self.live for lineno in candidates):
            self.kept += 1
            return node
        self.stubbed += 1
        node.body = _stub_body(node)
        return node

    def visit_FunctionDef(self, node):  # noqa: N802
        return self._process(node)

    def visit_AsyncFunctionDef(self, node):  # noqa: N802
        return self._process(node)


def _helper_insert_index(tree: ast.Module) -> int:
    """Index at which the stub helper may legally be inserted.

    ``from __future__ import ...`` must stay the first statement(s) of the
    module (after an optional docstring), so we skip past both.
    """
    idx = 0
    body = tree.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        idx = 1
    while (
        idx < len(body)
        and isinstance(body[idx], ast.ImportFrom)
        and body[idx].module == "__future__"
    ):
        idx += 1
    return idx


def strip_source(source: str, live: set[tuple[int, str]]) -> StripResult:
    """Return ``source`` with unused function bodies replaced by stubs.

    ``live`` is the set of ``(first_line, qualname)`` pairs observed for *this*
    file during tracing (see :meth:`TraceResult.live_in_file`).
    """
    tree = ast.parse(source)
    qualnames = _qualnames(tree)
    stripper = _Stripper(live, qualnames)
    new_tree = stripper.visit(tree)
    if stripper.stubbed:  # untouched modules don't need the helper
        helper = ast.parse(_STUB_HELPER).body
        idx = _helper_insert_index(new_tree)
        new_tree.body[idx:idx] = helper
    ast.fix_missing_locations(new_tree)
    out = ast.unparse(new_tree) + "\n"
    return StripResult(out, stripper.kept, stripper.stubbed)
