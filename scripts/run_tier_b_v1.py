#!/usr/bin/env python3
"""Run one mechanical Tier B stage using frozen private input bindings."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from moat.evals.tier_b.cli import workflow_main

if __name__ == "__main__":
    raise SystemExit(workflow_main())
