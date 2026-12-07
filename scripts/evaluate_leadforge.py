"""Offline, frozen chronological model versus rules evaluation."""

import argparse
import json
from pathlib import Path

from gtm_engine.prioritization.evaluate import run

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/leadforge"))
    args = parser.parse_args()
    report = run(Path("data/leadforge/derived-v1-intermediate-365d"), args.output)
    print(json.dumps(report, indent=2))
