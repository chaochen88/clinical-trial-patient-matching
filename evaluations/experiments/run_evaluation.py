"""Evaluate the application assessment engine against frozen criterion references."""

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from clinical_trial_patient_matching.assessment import engine
from clinical_trial_patient_matching.domain.identity import digest
from clinical_trial_patient_matching.infrastructure.environment import load_environment
from clinical_trial_patient_matching.infrastructure.paths import data_directory
from evaluations.error_analysis.reporting import read_jsonl, summarize
from evaluations.experiments.assessment_adapter import VERSION, run_coordinator_case


def load_cases(dataset, split, max_patients=None):
    inputs = read_jsonl(dataset / "inputs.jsonl")
    references = read_jsonl(dataset / "references.jsonl")
    source = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))
    if (
        digest(inputs) != source["input_hash"]
        or digest(references) != source["reference_hash"]
    ):
        raise ValueError("Frozen evaluation inputs or references changed")
    patients = json.loads((dataset / "splits.json").read_text(encoding="utf-8"))[split]
    if max_patients is not None:
        if max_patients < 1:
            raise ValueError("max-patients must be positive")
        patients = patients[:max_patients]
    selected = [case for case in inputs if case["patient_id"] in patients]
    if not selected:
        raise ValueError("No cases selected")
    gold = {row["annotation_id"]: row for row in references}
    if len(gold) != len(references) or len(
        {c["annotation_id"] for c in selected}
    ) != len(selected):
        raise ValueError("Duplicate evaluation identities")
    return selected, gold, source


def validate_rows(rows, cases, gold, complete=True):
    expected = {case["annotation_id"]: case for case in cases}
    seen = set()
    for row in rows:
        identifier = row["input"]["annotation_id"]
        if identifier in seen or identifier not in expected:
            raise ValueError("Unexpected or duplicate prediction identity")
        if row["input"] != expected[identifier] or row["expected"] != gold[identifier]:
            raise ValueError("Prediction does not match the frozen input and reference")
        seen.add(identifier)
    if complete and seen != set(expected):
        raise ValueError("Missing predictions must not be dropped from evaluation")


def main():
    load_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset", type=Path, default=data_directory() / "evaluations/dataset"
    )
    parser.add_argument(
        "--split", choices=("development", "validation", "test"), default="validation"
    )
    parser.add_argument("--max-patients", type=int)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--live", action="store_true", help="Authorize paid interpretation calls"
    )
    mode.add_argument(
        "--predictions", type=Path, help="Score saved predictions without API calls"
    )
    parser.add_argument("--model", help="Override the configured narrative model")
    parser.add_argument(
        "--prompt", choices=("baseline", "candidate"), default="baseline"
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cases, gold, source = load_cases(args.dataset, args.split, args.max_patients)
    model = args.model or os.getenv("ANTHROPIC_MODEL")
    if args.live and (not model or not os.getenv("ANTHROPIC_API_KEY")):
        parser.error("Configure ANTHROPIC_MODEL and ANTHROPIC_API_KEY for --live")
    prompt = engine.PROMPT if args.prompt == "baseline" else engine.PROMPT_V3
    config = {
        "version": VERSION,
        "engine": "coordinator",
        "split": args.split,
        "selection_hash": digest(cases),
        "source_manifest_hash": digest(source),
        "model": model if args.live else "recorded_predictions",
        "prompt_hash": digest(prompt),
        "interpretation_schema_hash": digest(
            engine.NarrativeInterpretation.model_json_schema()
        ),
        "temperature": 0,
        "max_tokens": 2048,
        "provider_timeout_seconds": 120,
        "provider_retries": 0,
        "repair_limit": 1,
        "engine_source_hash": digest(Path(engine.__file__).read_text(encoding="utf-8")),
        "adapter_source_hash": digest(
            Path(__file__)
            .with_name("assessment_adapter.py")
            .read_text(encoding="utf-8")
        ),
        "scope": "Pre-review criterion interpretation; retrieval and clinical "
        "validation are evaluated separately",
    }
    rows = read_jsonl(args.predictions) if args.predictions else []
    if args.predictions:
        validate_rows(rows, cases, gold)
        config["prediction_hash"] = digest(rows)
    output = args.output or data_directory() / "evaluations/runs" / datetime.now(
        UTC
    ).strftime("%Y%m%dT%H%M%S%fZ")
    manifest_path = output / "manifest.json"
    predictions_path = output / "Coordinator.jsonl"
    if output.exists():
        if not args.resume or not manifest_path.exists():
            raise ValueError("Choose a new output directory or resume an identical run")
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        if previous["configuration"] != config:
            raise ValueError("Resume configuration changed")
        if args.live and predictions_path.exists():
            rows = read_jsonl(predictions_path)
            validate_rows(rows, cases, gold, complete=False)
    output.mkdir(parents=True, exist_ok=True)
    manifest = {"configuration": config, "rows": len(cases), "status": "running"}
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if args.live:
        finished = {row["input"]["annotation_id"] for row in rows}
        with predictions_path.open("a", encoding="utf-8") as stream:
            for case in cases:
                if case["annotation_id"] in finished:
                    continue
                prediction = run_coordinator_case(case, model_name=model, prompt=prompt)
                row = {
                    "input": case,
                    "expected": gold[case["annotation_id"]],
                    "prediction": prediction,
                }
                stream.write(json.dumps(row) + "\n")
                stream.flush()
                rows.append(row)
    else:
        predictions_path.write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
    validate_rows(rows, cases, gold)
    summary = summarize({"Coordinator": rows}, output)
    manifest.update(status="completed", finished_at=datetime.now(UTC).isoformat())
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(output),
                "cases": len(rows),
                "accuracy": summary["Coordinator"]["accuracy"],
            }
        )
    )


if __name__ == "__main__":
    main()
