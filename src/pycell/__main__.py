"""Command-line interface: ``python -m pycell build ...``."""

from __future__ import annotations

import argparse
import sys

from .bundler import build_bundle
from .tracer import trace_script


def _build(args: argparse.Namespace) -> int:
    workload = args.trace or args.entry
    print(f"[pycell] tracing workload: {workload}", file=sys.stderr)
    trace = trace_script(workload)
    print(f"[pycell] observed {len(trace.live)} live functions", file=sys.stderr)

    report = build_bundle(
        args.entry,
        trace,
        args.output,
        include_stdlib=args.include_stdlib,
    )
    print(report.summary(), file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pycell")
    sub = parser.add_subparsers(dest="cmd", required=True)

    build = sub.add_parser("build", help="trace, strip and bundle a program")
    build.add_argument("--entry", required=True, help="program entry .py to bundle")
    build.add_argument(
        "--trace",
        help="workload to run for tracing (e.g. the test suite); "
        "defaults to running --entry itself",
    )
    build.add_argument("-o", "--output", required=True, help="output bundle path")
    build.add_argument(
        "--include-stdlib",
        action="store_true",
        help="embed stdlib modules too (default: rely on target interpreter)",
    )
    build.set_defaults(func=_build)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
