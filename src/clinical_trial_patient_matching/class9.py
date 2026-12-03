"""Run frozen public criterion experiments and export complete error analysis."""

import argparse
import json
import os
import threading
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from clinical_trial_patient_matching.criterion_evaluation import (
    bootstrap,
    evidence_metrics,
    score_rows,
    sentences,
)
from clinical_trial_patient_matching.criterion_matcher import (
    LOOKUP_PROMPT,
    PROMPT,
    VERSION,
    run_case,
)
from clinical_trial_patient_matching.extraction import digest
from clinical_trial_patient_matching.review_cli import load_environment


def read_jsonl(path):
    return [
        json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()
    ]


def public_preview(*, data, **kwargs):
    encoded = json.dumps(data, default=str)
    return (
        data
        if len(encoded) < 16000
        else {"preview": encoded[:16000], "truncated": True}
    )


def summarize(systems, output):
    summary = {}
    for name, rows in systems.items():
        summary[name] = score_rows(rows)
        usable = [
            r
            for r in rows
            if isinstance(r["input"]["criterion_text"], str)
            and r["input"]["criterion_text"].strip()
        ]
        if usable and len(usable) < len(rows):
            summary[name]["usable_source_subset"] = score_rows(usable)
        summary[name]["by_criterion_type"] = {
            kind: score_rows(selected)
            for kind in ("inclusion", "exclusion")
            if (selected := [r for r in rows if r["input"]["criterion_type"] == kind])
        }
    intervals = bootstrap(systems)
    (output / "metrics.json").write_text(json.dumps(summary, indent=2))
    (output / "uncertainty.json").write_text(json.dumps(intervals, indent=2))
    # Select a reproducible spread across systems/types; reference answers are
    # used here, after inference, solely to identify failures for analysis.
    errors, seen = [], set()
    order = [n for n in ("C", "B", "A", "C_without_verification") if n in systems]
    order.extend(n for n in systems if n not in order)
    for name in order:
        rows = systems[name]
        system_errors = 0
        for row in rows:
            pred, gold = row["prediction"], row["expected"]
            overlap = evidence_metrics(pred.get("sentences", []), gold["sentences"])
            if (
                pred["processing_status"] == "complete"
                and pred["status"] == gold["status"]
                and (overlap["f1"] in {None, 1.0})
            ):
                continue
            key = row["input"]["annotation_id"]
            if (
                key in seen
                or len(errors) >= 20
                or system_errors >= max(1, 20 // len(systems))
            ):
                continue
            seen.add(key)
            system_errors += 1
            source = sentences(row["input"]["note"])
            if pred["processing_status"] != "complete":
                stage, cause, fix = (
                    "processing",
                    "timeout_or_invalid_output",
                    "Inspect the saved error and transport/schema boundary.",
                )
            elif name == "A" and pred["status"] == "unknown":
                stage, cause, fix = (
                    "criterion assessment",
                    "unsupported_rule",
                    "Add a reviewed development-only mapping "
                    "or retain narrative assessment.",
                )
            elif pred["status"] == gold["status"]:
                stage, cause, fix = (
                    "evidence selection",
                    "sentence_disagreement",
                    "Review extra/omitted sentences; overlap is not "
                    "a clinical entailment judgment.",
                )
            else:
                stage, cause, fix = (
                    "criterion assessment",
                    "decision_disagreement",
                    "Review negation, polarity, timing and all logical "
                    "clauses against the frozen note.",
                )
            errors.append(
                {
                    "system": name,
                    "annotation_id": key,
                    "patient_id": row["input"]["patient_id"],
                    "trial_id": row["input"]["trial_id"],
                    "criterion": row["input"]["criterion_text"],
                    "criterion_type": row["input"]["criterion_type"],
                    "expected": gold["status"],
                    "predicted": pred["status"],
                    "stage": stage,
                    "error_category": cause,
                    "targeted_fix": fix,
                    "reason": pred["reason"],
                    "error_type": pred.get("error_type"),
                    "expert_sources": [
                        {"id": i, "text": source[i]} for i in gold["sentences"]
                    ],
                    "predicted_sources": [
                        {"id": i, "text": source.get(i, "INVALID ID")}
                        for i in pred["sentences"]
                    ],
                    "review_status": "triage_requires_source_review",
                }
            )
    (output / "error-analysis.json").write_text(json.dumps(errors, indent=2))
    lines = [
        "# Class 9 criterion comparison",
        "",
        "Pre-review predictions against the frozen expert annotations. "
        "No heatmap assumed-pass policy is used.",
        "",
        "| System | Accuracy | Macro-F1 | Completion | Evidence F1 | "
        "p50 / p95 seconds | Input / output tokens | Tool attempts |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, values in summary.items():
        evidence = values["evidence"]["f1"]
        latency = (
            "not recorded"
            if values["p50_active_seconds"] is None
            else f"{values['p50_active_seconds']:.3f} / "
            f"{values['p95_active_seconds']:.3f}"
        )
        tokens = (
            "not recorded"
            if any(r["prediction"].get("usage_unavailable") for r in systems[name])
            else f"{values['input_tokens']} / {values['output_tokens']}"
        )
        lines.append(
            f"| {name} | {values['accuracy']:.3f} | {values['macro_f1']:.3f} | "
            f"{values['completion_coverage']:.1%} | "
            f"{evidence if evidence is None else round(evidence, 3)} | "
            f"{latency} | {tokens} | "
            f"{values['tool_attempts']} |"
        )
    lines.extend(
        [
            "",
            "Macro-F1 uses all four fixed labels and zero division = 0. "
            "Failures remain in the denominator.",
            "Evidence metrics exclude empty-reference rows, reported separately. "
            "Sentence agreement does not establish entailment.",
            "C_without_verification reuses exactly C's pre-verification output: "
            "a paired citation-check ablation, not another provider run.",
            "Its latency and tokens are inherited from C; exclude that row "
            "when summing physical provider usage. C has more compute than B, "
            "so their difference does not isolate a tool-only effect.",
            "Costs remain unspecified without supplied pricing; returned token "
            "usage and all attempt counts are retained.",
            "Confidence intervals use 1,000 paired patient-cluster bootstrap "
            "replicates; see uncertainty.json.",
            "TrialGPT_released, when present, is the original released GPT-4 "
            "prediction on these exact inputs, not a fresh reproduction. "
            "Its historical latency and token usage are unavailable.",
            "Coordinator, when present, uses the actual assessment engine with "
            "verbatim-note profiles and no new numeric mappings. It measures "
            "pre-review narrative decisions, not retrieval/extraction quality "
            "or verified enrollment decisions.",
            "",
            "## Error triage",
            "",
            "| Case | System | Stage | Expected | Predicted | Follow-up |",
            "|---|---|---|---|---|---|",
        ]
    )
    for error in errors:
        lines.append(
            f"| {error['annotation_id']} | {error['system']} | {error['stage']} | "
            f"{error['expected']} | {error['predicted']} | {error['targeted_fix']} |"
        )
    (output / "comparison.md").write_text("\n".join(lines) + "\n")
    return summary


def main():
    load_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("data/class9/dataset"))
    parser.add_argument(
        "--split", choices=("development", "validation", "test"), default="test"
    )
    parser.add_argument("--max-patients", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run bounded paid model calls and publish Langfuse experiments",
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--engine", choices=("benchmark", "coordinator"), default="benchmark"
    )
    parser.add_argument(
        "--released-source", type=Path, default=Path("data/class6/annotations")
    )
    args = parser.parse_args()
    if args.engine == "coordinator" and not args.live:
        parser.error("The coordinator assessment evaluation requires --live")
    inputs = read_jsonl(args.dataset / "inputs.jsonl")
    gold = {
        r["annotation_id"]: r for r in read_jsonl(args.dataset / "references.jsonl")
    }
    source_manifest = json.loads((args.dataset / "manifest.json").read_text())
    splits = json.loads((args.dataset / "splits.json").read_text())
    patient_ids = splits[args.split]
    if args.max_patients is not None:
        if args.max_patients < 1:
            raise ValueError("max-patients must be positive")
        patient_ids = patient_ids[: args.max_patients]
    selected = [r for r in inputs if r["patient_id"] in patient_ids]
    if not selected:
        raise ValueError("No selected cases")
    if (
        digest(inputs) != source_manifest["input_hash"]
        or digest(list(gold.values())) != source_manifest["reference_hash"]
    ):
        raise ValueError("Frozen evaluation inputs or references changed")
    output = args.output or Path("data/class9/runs") / datetime.now(UTC).strftime(
        "%Y%m%dT%H%M%SZ"
    )
    output.mkdir(parents=True, exist_ok=True)
    model_name = os.getenv("ANTHROPIC_MODEL") if args.live else "none"
    config = {
        "version": VERSION,
        "split": args.split,
        "patient_ids": patient_ids,
        "source_manifest_hash": digest(source_manifest),
        "selection_hash": digest(selected),
        "reference_hash": source_manifest["reference_hash"],
        "model": model_name,
        "temperature": 0,
        "max_tokens": 700,
        "provider_timeout_seconds": 45,
        "provider_retries": 0,
        "prompt_hash": digest(PROMPT),
        "lookup_prompt_hash": digest(LOOKUP_PROMPT),
        "budgets": {
            "A": {"model": 0, "tool": 0},
            "B": {"model": 1, "tool": 0},
            "C": {"model": 2, "tool": 1},
        },
        "max_concurrency": 3,
        "test_status": "untouched_by_prompt_tuning"
        if args.split == "test"
        else "development_or_validation",
        "scope": "patient-separated; trial overlap retained in dataset audit",
    }
    config["engine"] = args.engine
    if args.engine == "coordinator":
        from clinical_trial_patient_matching import assessment, coordinator_evaluation

        config.update(
            version=coordinator_evaluation.VERSION,
            prompt_hash=digest(assessment.PROMPT),
            max_tokens=2048,
            provider_timeout_seconds=120,
            budgets={"Coordinator": {"model": 2, "tool": 0}},
            repair_limit=1,
            engine_source_hash=digest(Path(assessment.__file__).read_text()),
            adapter_source_hash=digest(
                Path(coordinator_evaluation.__file__).read_text()
            ),
            scope="Actual coordinator narrative assessment on verbatim-note profiles; "
            "no reviewed numeric mappings, extraction or retrieval benchmark",
        )
    manifest_path = output / "manifest.json"
    if manifest_path.exists():
        previous = json.loads(manifest_path.read_text())
        if not args.resume or previous["configuration"] != config:
            raise ValueError(
                "Use a new output folder or --resume with identical configuration"
            )
    manifest = {
        "configuration": config,
        "rows": len(selected),
        "status": "running",
        "labels": dict(Counter(gold[r["annotation_id"]]["status"] for r in selected)),
        "cache_policy": "no prediction reuse"
        if not args.resume
        else "exact configuration/input resume only",
        "experiments": [],
    }
    manifest_path.write_text(json.dumps(manifest, indent=2))
    print(
        json.dumps(
            {
                "split": args.split,
                "patients": len(patient_ids),
                "rows": len(selected),
                "output": str(output),
            },
            indent=2,
        ),
        flush=True,
    )
    model, client, dataset = None, None, None
    if args.live:
        from langchain_anthropic import ChatAnthropic
        from langfuse import Langfuse

        if not model_name or not os.getenv("ANTHROPIC_API_KEY"):
            raise ValueError("Configure ANTHROPIC_MODEL and ANTHROPIC_API_KEY")
        model = ChatAnthropic(
            model=model_name, temperature=0, max_tokens=700, max_retries=0, timeout=45
        )
        client = Langfuse(timeout=20, mask=public_preview)
        if not client.auth_check():
            raise RuntimeError("Langfuse authentication failed")
        dataset_name = f"class9-{args.split}-{digest(selected)[:12]}"
        client.create_dataset(
            name=dataset_name,
            metadata={
                "source_revision": source_manifest["source"]["revision"],
                "selection_hash": digest(selected),
                "split": args.split,
            },
        )
        for item in selected:
            client.create_dataset_item(
                dataset_name=dataset_name,
                id=digest([dataset_name, item]),
                input=item,
                expected_output=gold[item["annotation_id"]],
            )
        dataset = client.get_dataset(dataset_name)
        if {digest(i.input) for i in dataset.items} != {digest(i) for i in selected}:
            raise ValueError("Remote dataset does not match frozen local inputs")
        if any(
            i.expected_output != gold[i.input["annotation_id"]] for i in dataset.items
        ):
            raise ValueError("Remote references do not match frozen local references")
        manifest["dataset_name"] = dataset_name
    lock = threading.Lock()
    systems = {}
    names = ["A", "B", "C", "C_without_verification"] if args.live else ["A"]
    if args.engine == "coordinator":
        names = ["Coordinator"]
    for system in names:
        rows = {}
        prediction_path = output / f"{system}.jsonl"
        if args.resume and prediction_path.exists():
            rows = {r["input"]["annotation_id"]: r for r in read_jsonl(prediction_path)}
        by_id = {r["input"]["annotation_id"]: r for r in systems.get("C", [])}

        def task(
            *,
            item,
            _system=system,
            rows=rows,
            by_id=by_id,
            prediction_path=prediction_path,
            **kwargs,
        ):
            case = item.input  # No expected_output access in the matcher/task.
            identifier = case["annotation_id"]
            if identifier in rows:
                return rows[identifier]["prediction"]
            if _system == "C_without_verification":
                pred = dict(by_id[identifier]["prediction"]["before_verification"])
                pred["cache_reused"] = True
            else:
                from langfuse.langchain import CallbackHandler

                callback = CallbackHandler() if client else None
                runner = run_case
                runner_args = (case, _system, model)
                if _system == "Coordinator":
                    runner = coordinator_evaluation.run_coordinator_case
                    runner_args = (case, model_name)
                pred = runner(
                    *runner_args,
                    config={
                        "recursion_limit": 12,
                        "callbacks": [callback] if callback else [],
                        "metadata": {
                            "system": _system,
                            "prompt_version": config["version"],
                        },
                    },
                )
            pred["trace_id"] = client.get_current_trace_id() if client else None
            row = {"input": case, "expected": gold[identifier], "prediction": pred}
            row["input_version"] = digest(case)
            row["scores"] = {
                "criterion_correct": int(
                    pred["processing_status"] == "complete"
                    and pred["status"] == gold[identifier]["status"]
                ),
                "citation_exists": pred["citations_exist"],
                "evidence": evidence_metrics(
                    pred["sentences"]
                    if pred["processing_status"] == "complete"
                    else [],
                    gold[identifier]["sentences"],
                ),
            }
            with lock:
                with prediction_path.open("a") as stream:
                    stream.write(json.dumps(row) + "\n")
                rows[identifier] = row
                if len(rows) % 10 == 0:
                    print(
                        f"{_system}: {len(rows)}/{len(selected)} cases saved",
                        flush=True,
                    )
            return pred

        if client:
            from langfuse import Evaluation

            def decision_evaluator(*, output, expected_output, **kwargs):
                return Evaluation(
                    name="criterion_correct",
                    value=int(
                        output["processing_status"] == "complete"
                        and output["status"] == expected_output["status"]
                    ),
                    data_type="BOOLEAN",
                )

            def evidence_evaluator(*, output, expected_output, **kwargs):
                result = evidence_metrics(
                    output["sentences"], expected_output["sentences"]
                )
                return Evaluation(
                    name="empty_reference"
                    if result["empty_reference"]
                    else "evidence_f1",
                    value=1 if result["empty_reference"] else result["f1"],
                )

            def completed_evaluator(*, output, **kwargs):
                return Evaluation(
                    name="processing_complete",
                    value=int(output["processing_status"] == "complete"),
                    data_type="BOOLEAN",
                )

            result = dataset.run_experiment(
                name=f"Class 9 {system}",
                run_name=f"{output.name}-{system}-{digest(config)[:8]}",
                task=task,
                evaluators=[
                    decision_evaluator,
                    evidence_evaluator,
                    completed_evaluator,
                ],
                max_concurrency=3,
                metadata={"system": system, **config},
            )
            manifest["experiments"].append(
                {
                    "system": system,
                    "url": result.experiment_url,
                    "experiment_id": result.experiment_id,
                }
            )
            client.flush()
        else:
            from types import SimpleNamespace

            for case in selected:
                task(item=SimpleNamespace(input=case))
        if len(rows) != len(selected) or set(rows) != {
            r["annotation_id"] for r in selected
        }:
            raise RuntimeError(
                "Incomplete experiment: missing cases must not be dropped"
            )
        systems[system] = [rows[r["annotation_id"]] for r in selected]
        manifest_path.write_text(json.dumps(manifest, indent=2))
    if args.engine == "coordinator":
        released = coordinator_evaluation.released_trialgpt(
            selected, gold, source_manifest, args.released_source
        )
        systems["TrialGPT_released"] = released
        (output / "TrialGPT_released.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in released)
        )
    summary = summarize(systems, output)
    manifest.update(status="completed", finished_at=datetime.now(UTC).isoformat())
    manifest_path.write_text(json.dumps(manifest, indent=2))
    print(
        json.dumps(
            {
                "status": "completed",
                "output": str(output),
                "accuracy": {k: v["accuracy"] for k, v in summary.items()},
                "experiments": manifest["experiments"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
