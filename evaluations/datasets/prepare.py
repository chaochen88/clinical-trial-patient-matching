"""Prepare pinned criterion references without model calls or answer leakage."""

import argparse
import json
from pathlib import Path

from evaluations.datasets.criterion_annotations import prepare_release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/evaluations/source"))
    parser.add_argument("--output", type=Path, default=Path("data/evaluations/dataset"))
    args = parser.parse_args()
    manifest = prepare_release(args.source, args.output)
    print(
        json.dumps(
            {
                "counts": manifest["counts"],
                "training_flag_overlap": manifest["training_flag_overlapping_patients"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
