"""Uniform disclosure-safe command-line entry points."""

import argparse
import sqlite3
import sys
from pathlib import Path

from moat.evals.errors import EvalHarnessError
from moat.evals.util import path_is_within

from .contracts import TierBError, read_json, require
from .manifest import build_manifest, mechanical_roots, private_path
from .workflow import execute, prepare, verify_review_freeze, write_once

REPO = Path(__file__).resolve().parents[3]


class TierBParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Tier B failed. Check command syntax with --help.\n")


def _run(operation):
    try:
        operation()
    except TierBError as exc:
        print(f"Tier B failed. {exc}", file=sys.stderr)
        return 1
    except (EvalHarnessError, OSError, sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError):
        print("Tier B failed. Check private bindings, phase status and input schemas.", file=sys.stderr)
        return 1
    print("Tier B mechanical step completed.")
    return 0


def manifest_main():
    parser = TierBParser(description="Freeze a separate private Tier B manifest.")
    parser.add_argument("--config", type=Path, required=True, help="private JSON phase configuration")
    parser.add_argument("--out", type=Path, required=True, help="new private manifest")
    args = parser.parse_args()

    def run():
        config = args.config.resolve()
        require(not path_is_within(config, REPO), "Tier B configuration is inside the repository")
        data = build_manifest(read_json(config), REPO)
        protected = mechanical_roots(data, Path(data["mechanical"]["path"]))
        private_path(config, REPO, protected)
        verify_review_freeze(data, REPO)
        out = args.out.absolute()
        require(out.resolve() == out, "Tier B manifest output must be canonical")
        private_path(out, REPO, protected)
        require(not path_is_within(out, Path(data["benchmark_directory"]))
                and out != Path(data["outputs"]["public_report"]), "Tier B manifest output overlaps protected storage")
        write_once(out, data)

    return _run(run)


def workflow_main():
    parser = TierBParser(description="Run a mechanical Tier B stage. Judgment files come from external sessions.")
    parser.add_argument("action", choices=("prepare", "freeze-themes", "review-input", "review-documents", "scope-consensus",
                                          "packets", "judge-exchange", "reconcile", "human-input", "report"))
    parser.add_argument("--input", type=Path, required=True, help="private prepare config or frozen phase manifest")
    parser.add_argument("--extra", help="private atomicity log, review bindings, judge slot or audit expansion cohort")
    args = parser.parse_args()

    def run():
        path = args.input.resolve()
        require(not path_is_within(path, REPO), "Tier B private input is inside the repository")
        data = read_json(path)
        if args.action == "prepare":
            prepare(data, REPO)
        else:
            require(isinstance(data, dict) and "mechanical" in data, "Tier B manifest is missing")
            private_path(path, REPO, mechanical_roots(data, Path(data["mechanical"]["path"])))
            execute(args.action, data, REPO, args.extra)

    return _run(run)
