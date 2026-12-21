"""CLI entrypoint for calc."""

from __future__ import annotations
import json
import sys
from calc.parser import CalcError, evaluate, format_number


def run_cli(argv: list[str]) -> tuple[int, str, str]:
    if not argv:
        return 2, "", "usage: calc <eval|stats> ...\n"
    cmd = argv[0]
    if cmd == "eval":
        if len(argv) < 2:
            return 2, "", "usage: calc eval <expression>\n"
        expr = " ".join(argv[1:])
        try:
            res = evaluate(expr)
            return 0, format_number(res) + "\n", ""
        except CalcError as exc:
            return 1, "", f"error: {exc}\n"
    # TODO: implement `stats` subcommand accepting numeric args and printing JSON:
    # {"count": N, "mean": ..., "median": ..., "p95": ...}
    # using nearest-rank method for p95: index = ceil(0.95 * N) - 1 (0-based on sorted values).
    # Error with exit code 1 and "error: ..." on stderr if no numbers or invalid number.
    return 2, "", f"unknown command: {cmd}\n"


def main() -> int:
    code, out, err = run_cli(sys.argv[1:])
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
