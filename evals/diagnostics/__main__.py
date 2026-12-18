"""Offline break-down of stored first-pass results. Does not rerun any model."""

import argparse
import json
from pathlib import Path

from evals.common import save

from . import diagnostics

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional JSON report path")
    args = parser.parse_args()
    data = diagnostics()
    if args.output:
        save(args.output, data)
    for section in ("parsing", "retrieval"):
        summary = {
            k: v
            for k, v in data[section].items()
            if k not in {"failures", "rows", "groupMeanNdcgDelta"}
        }
        print(section, json.dumps(summary))
