"""Command-line interface: ``python -m pycell build ...``."""

from __future__ import annotations

import argparse
import shlex
import sys

from .bundler import build_bundle
from .tracer import trace_pytest, trace_script


def _build(args: argparse.Namespace) -> int:
    excludes: tuple[str, ...] = ()
    if args.exclude:
        excludes += tuple(x.strip() for x in args.exclude.split(",") if x.strip())

    if args.trace_pytest is not None:
        pytest_args = shlex.split(args.trace_pytest)
        print(f"[pycell] tracing pytest run: {pytest_args}", file=sys.stderr)
        # Marks the trace as pytest-driven; build_bundle then excludes
        # pytest's own infrastructure automatically.
        trace = trace_pytest(pytest_args)
    else:
        workload = args.trace or args.entry
        print(f"[pycell] tracing workload: {workload}", file=sys.stderr)
        trace = trace_script(workload)

    print(f"[pycell] observed {len(trace.live)} live functions", file=sys.stderr)

    report = build_bundle(
        args.entry,
        trace,
        args.output,
        include_stdlib=args.include_stdlib,
        package_complete=not args.no_package_complete,
        extra_excludes=excludes,
    )
    print(report.summary(), file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pycell")
    sub = parser.add_subparsers(dest="cmd", required=True)

    build = sub.add_parser("build", help="trace, strip and bundle a program")
    build.add_argument("--entry", required=True, help="program entry .py to bundle")
    workload = build.add_mutually_exclusive_group()
    workload.add_argument(
        "--trace",
        help="workload script to run for tracing (e.g. a test runner); "
        "defaults to running --entry itself",
    )
    workload.add_argument(
        "--trace-pytest",
        metavar="PYTEST_ARGS",
        help="trace a pytest session instead, e.g. --trace-pytest 'tests/ -q'; "
        "test files and pytest infrastructure are excluded from the bundle",
    )
    build.add_argument("-o", "--output", required=True, help="output bundle path")
    build.add_argument(
        "--include-stdlib",
        action="store_true",
        help="embed stdlib modules too (default: rely on target interpreter)",
    )
    build.add_argument(
        "--no-package-complete",
        action="store_true",
        help="do not embed never-imported sibling files of bundled packages",
    )
    build.add_argument(
        "--exclude",
        help="comma-separated top-level module names to never bundle",
    )
    build.set_defaults(func=_build)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
