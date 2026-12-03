"""Prepare the pinned Class 9 release without model calls or answer leakage."""

import argparse
import json
from pathlib import Path

from clinical_trial_patient_matching.criterion_evaluation import prepare_release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/class6/annotations"))
    parser.add_argument("--output", type=Path, default=Path("data/class9/dataset"))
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
