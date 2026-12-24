"""Summarize application assessment runs and produce source-review queues."""

import json
from pathlib import Path

from evaluations.datasets.criterion_annotations import (
    bootstrap,
    evidence_metrics,
    score_rows,
    sentences,
)


def read_jsonl(path):
    return [
        json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()
    ]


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
    order = list(systems)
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
        "# Screening assessment evaluation",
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
