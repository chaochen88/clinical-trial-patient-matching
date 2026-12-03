"""Compare saved production predictions, UI display policy, and released TrialGPT.

Reads completed results only. Makes no provider calls and changes no predictions.
"""

import argparse
import csv
import json
from pathlib import Path

from clinical_trial_patient_matching import coordinator
from clinical_trial_patient_matching.class9 import read_jsonl, summarize
from clinical_trial_patient_matching.extraction import digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    manifest = json.loads((args.run / "manifest.json").read_text())
    if manifest["status"] != "completed":
        raise ValueError("Wait for the frozen live evaluation to complete")
    raw = read_jsonl(args.run / "Coordinator.jsonl")
    baseline = read_jsonl(args.run / "TrialGPT_released.jsonl")
    if len(raw) != manifest["rows"]:
        raise ValueError("Incomplete source run")
    display, changed = [], []
    for row in raw:
        prediction = dict(row["prediction"])
        result = prediction.get("engine_result")
        outcome = coordinator.screening_outcome(result) if result else "unknown"
        prediction.update(
            display_outcome=outcome,
            cache_reused=True,
            origin="display_policy_reinterpretation_no_additional_inference",
        )
        if outcome == "assumed_pass":
            changed.append(row["input"]["annotation_id"])
            prediction.update(
                status="not_met",
                reason="UI assumed pass from missing exclusion evidence; "
                "not a verified clinical clearance. " + prediction["reason"],
            )
        display.append({**row, "prediction": prediction})
    systems = {
        "Coordinator": raw,
        "Coordinator_display_policy": display,
        "TrialGPT_released": baseline,
    }
    output = args.run / "accuracy-report"
    output.mkdir(exist_ok=True)
    metrics = summarize(systems, output)
    audit = {
        "source_manifest_hash": digest(manifest),
        "source_predictions_hash": digest(raw),
        "display_policy_source_hash": digest(Path(coordinator.__file__).read_text()),
        "display_assumed_pass_annotation_ids": sorted(changed),
        "additional_model_calls": 0,
        "policy": "Map UI assumed_pass to exclusion not_met only to measure "
        "display-label agreement. It does not establish clinical absence.",
        "usage": "Display rows inherit original usage; do not double-count them. "
        "Historical TrialGPT usage and latency are unavailable.",
    }
    (output / "display-policy-audit.json").write_text(json.dumps(audit, indent=2))
    by_id = {r["input"]["annotation_id"]: r for r in baseline}
    with (output / "case-comparison.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "annotation_id",
                "patient_id",
                "trial_id",
                "criterion_type",
                "expert_status",
                "coordinator_status",
                "processing_status",
                "display_outcome",
                "display_predicate",
                "trialgpt_status",
                "trace_id",
            ]
        )
        for original, shown in zip(raw, display, strict=True):
            case, pred = original["input"], original["prediction"]
            released = by_id[case["annotation_id"]]
            if released["input"] != case:
                raise ValueError("Released comparison input mismatch")
            writer.writerow(
                [
                    case["annotation_id"],
                    case["patient_id"],
                    case["trial_id"],
                    case["criterion_type"],
                    original["expected"]["status"],
                    pred["status"],
                    pred["processing_status"],
                    shown["prediction"]["display_outcome"],
                    shown["prediction"]["status"],
                    released["prediction"]["status"],
                    pred.get("trace_id"),
                ]
            )
    print(
        json.dumps(
            {
                "output": str(output),
                "assumed_passes": len(changed),
                "accuracy": {
                    name: values["accuracy"] for name, values in metrics.items()
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
