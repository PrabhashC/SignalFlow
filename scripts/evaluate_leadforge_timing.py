"""Reproduce the independent day-14 versus day-30 LeadForge experiment."""

import argparse
from pathlib import Path

from gtm_engine.prioritization.timing import run

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/leadforge-timing/v1"))
    args = parser.parse_args()
    report = run(
        args.output,
        Path("config/leadforge_timing_protocol.json"),
        Path("config/leadforge_protocol.json"),
    )
    print(f"Validation selected day {report['primary_day_selected_on_validation']}")
    print(f"Report written to {args.output / 'report.json'}")
