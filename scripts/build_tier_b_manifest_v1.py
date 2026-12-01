#!/usr/bin/env python3
"""Freeze a phase of the isolated Tier B execution."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from moat.evals.tier_b.cli import manifest_main

if __name__ == "__main__":
    raise SystemExit(manifest_main())
