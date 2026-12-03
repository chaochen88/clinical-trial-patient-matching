"""Score original released TrialGPT predictions locally on our frozen split."""

import argparse
import json
from pathlib import Path

from clinical_trial_patient_matching.class9 import read_jsonl, summarize
from clinical_trial_patient_matching.coordinator_evaluation import released_trialgpt
from clinical_trial_patient_matching.extraction import digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("data/class9/dataset"))
    parser.add_argument("--source", type=Path, default=Path("data/class6/annotations"))
    parser.add_argument("--split", choices=("validation", "test"), default="test")
    parser.add_argument(
        "--output", type=Path, default=Path("data/class9/trialgpt-released-test-v1")
    )
    args = parser.parse_args()
    source = json.loads((args.dataset / "manifest.json").read_text())
    inputs = read_jsonl(args.dataset / "inputs.jsonl")
    references = read_jsonl(args.dataset / "references.jsonl")
    if (
        digest(inputs) != source["input_hash"]
        or digest(references) != source["reference_hash"]
    ):
        raise ValueError("Frozen inputs or references changed")
    patients = json.loads((args.dataset / "splits.json").read_text())[args.split]
    selected = [case for case in inputs if case["patient_id"] in patients]
    gold = {r["annotation_id"]: r for r in references}
    rows = released_trialgpt(selected, gold, source, args.source)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "TrialGPT_released.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows)
    )
    manifest = {
        "system": "original released TrialGPT GPT-4 predictions",
        "split": args.split,
        "patient_ids": patients,
        "rows": len(rows),
        "source": source["source"],
        "selection_hash": digest(selected),
        "model_calls_performed": 0,
        "external_exports": False,
        "latency_and_usage": "historical values unavailable",
    }
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2))
    summary = summarize({"TrialGPT_released": rows}, args.output)
    values = summary["TrialGPT_released"]
    print(json.dumps({k: values[k] for k in ("rows", "accuracy", "macro_f1")}))


if __name__ == "__main__":
    main()
