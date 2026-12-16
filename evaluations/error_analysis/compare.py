"""Compare saved validation revisions without model calls or changing artifacts."""

import argparse
import json
from pathlib import Path

from evaluations.error_analysis.reporting import read_jsonl


def compare(before, after):
    def indexed(rows):
        result = {row["input"]["annotation_id"]: row for row in rows}
        if len(result) != len(rows):
            raise ValueError("Duplicate annotation IDs")
        return result

    old, new = indexed(before), indexed(after)
    if not old or old.keys() != new.keys():
        raise ValueError("Runs must contain identical nonempty case selections")
    changes = []
    for identifier in sorted(old):
        a, b = old[identifier], new[identifier]
        if a["input"] != b["input"] or a["expected"] != b["expected"]:
            raise ValueError("Inputs and reference labels must match exactly")
        p, q = a["prediction"], b["prediction"]
        if (p["status"], p["processing_status"]) != (
            q["status"],
            q["processing_status"],
        ):
            changes.append(
                {
                    "annotation_id": identifier,
                    "expected": a["expected"]["status"],
                    "before": p["status"],
                    "after": q["status"],
                    "before_processing": p["processing_status"],
                    "after_processing": q["processing_status"],
                }
            )

    def metrics(rows):
        correct = failures = unsafe_clearances = calls = tokens = 0
        for row in rows:
            pred, gold = row["prediction"], row["expected"]["status"]
            complete = pred["processing_status"] == "complete"
            correct += complete and pred["status"] == gold
            failures += not complete
            unsafe_clearances += (
                complete
                and row["input"]["criterion_type"] == "exclusion"
                and pred["status"] == "not_met"
                and gold in {"unknown", "met"}
            )
            calls += pred.get("model_attempts", 0)
            tokens += pred.get("input_tokens", 0) + pred.get("output_tokens", 0)
        return {
            "cases": len(rows),
            "patients": len({r["input"]["patient_id"] for r in rows}),
            "correct": correct,
            "accuracy": correct / len(rows),
            "processing_failures": failures,
            "erroneous_exclusion_clearances": unsafe_clearances,
            "model_attempts": calls,
            "returned_tokens": tokens,
        }

    return {
        "before": metrics(before),
        "after": metrics(after),
        "changes": changes,
        "interpretation": "Validation comparison only; not independent clinical "
        "validation or a new held-out test estimate.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(compare(read_jsonl(args.before), read_jsonl(args.after)), indent=2)
    )


if __name__ == "__main__":
    main()
