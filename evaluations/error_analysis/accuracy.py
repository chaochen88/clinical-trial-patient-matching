"""Offline development audit and source-review queues for paired model studies."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from clinical_trial_patient_matching.domain.identity import digest
from evaluations.datasets.criterion_annotations import sentences
from evaluations.error_analysis.reporting import read_jsonl, summarize


def development_audit(inputs, references, splits):
    patients = set(splits["development"])
    rows = [r for r in inputs if r["patient_id"] in patients]
    gold = {r["annotation_id"]: r for r in references}
    features = Counter()
    for row in rows:
        text = row["criterion_text"] or ""
        features["invalid_criterion"] += not text.strip()
        features["numeric_predicate"] += bool(re.search(r"\d|[<>≤≥]", text))
        features["compound_predicate"] += bool(re.search(r"\b(and|or)\b", text, re.I))
        features["temporal_predicate"] += bool(
            re.search(
                r"\b(prior|previous|within|before|after|months?|years?)\b", text, re.I
            )
        )
        features["empty_expert_evidence"] += not gold[row["annotation_id"]]["sentences"]
        features["note_exceeds_40_sentences"] += len(sentences(row["note"])) > 40
    return {
        "split": "development",
        "cases": len(rows),
        "patients": len(patients),
        "input_hash": digest(rows),
        "labels": dict(Counter(gold[r["annotation_id"]]["status"] for r in rows)),
        "criterion_types": dict(Counter(r["criterion_type"] for r in rows)),
        "empty_expert_evidence_by_label": dict(
            Counter(
                gold[r["annotation_id"]]["status"]
                for r in rows
                if not gold[r["annotation_id"]]["sentences"]
            )
        ),
        "overlapping_source_features": dict(features),
        "interpretation": "Source audit, not model error counts. Empty expert "
        "references do not establish that evidence is missing. Feature flags "
        "are heuristics, not reviewed executable rules.",
    }


def error_queue(rows):
    counts, review = Counter(), []
    for row in rows:
        pred, expected = row["prediction"], row["expected"]["status"]
        if pred["processing_status"] != "complete":
            category = "processing_failure"
        elif pred["status"] == expected:
            continue
        elif expected == "not_applicable":
            category = "applicability_disagreement"
        elif pred["status"] == "unknown" and expected == "not_met":
            category = "evidence_gap_or_absence_policy_disagreement"
        elif pred["status"] == "unknown":
            category = "unresolved_reference_positive"
        else:
            category = "decisive_predicate_disagreement"
        counts[category] += 1
        note = sentences(row["input"]["note"])
        review.append(
            {
                "annotation_id": row["input"]["annotation_id"],
                "patient_id": row["input"]["patient_id"],
                "criterion_type": row["input"]["criterion_type"],
                "criterion": row["input"]["criterion_text"],
                "category": category,
                "expected": expected,
                "predicted": pred["status"],
                "reason": pred["reason"],
                "processing_findings": (pred.get("engine_result") or {}).get(
                    "findings", []
                ),
                "source_note": row["input"]["note"],
                "expert_evidence": {
                    str(i): note[i] for i in row["expected"]["sentences"]
                },
                "predicted_evidence": {
                    str(i): note[i] for i in pred.get("sentences", []) if i in note
                },
                "review_status": "pending_source_review",
                "reviewed_cause": None,
                "reviewer": None,
            }
        )
    return {"error_counts": dict(counts), "errors": len(review)}, review


def token_cost(rows, pricing):
    missing = sum(r["prediction"].get("calls_without_usage", 0) for r in rows)
    cost = (
        sum(
            r["prediction"].get("input_tokens", 0) * pricing["input_per_million"]
            + r["prediction"].get("output_tokens", 0) * pricing["output_per_million"]
            for r in rows
        )
        / 1_000_000
    )
    unavailable = missing or any(r["prediction"].get("usage_unavailable") for r in rows)
    return {
        "estimated_standard_cost_usd": None if unavailable else cost,
        "known_usage_standard_cost_usd": cost,
        "calls_without_usage": missing,
        "pricing": pricing,
        "note": "Standard uncached token-rate estimate, not an invoice. "
        "No discounts, taxes, trace hosting, or unreported usage included.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset", type=Path, default=Path("data/evaluations/dataset")
    )
    parser.add_argument("--runs", type=Path, nargs="*", default=[])
    parser.add_argument("--pricing", type=Path, help="Versioned per-model USD rates")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    inputs = read_jsonl(args.dataset / "inputs.jsonl")
    references = read_jsonl(args.dataset / "references.jsonl")
    splits = json.loads((args.dataset / "splits.json").read_text())
    source = json.loads((args.dataset / "manifest.json").read_text())
    if (
        digest(inputs) != source["input_hash"]
        or digest(references) != source["reference_hash"]
    ):
        raise ValueError("Frozen source content has changed")
    # Read and validate all runs before writing any report.
    systems, configs, breakdown, queue = {}, [], {}, []
    source_by_id = {r["annotation_id"]: r for r in inputs}
    gold_by_id = {r["annotation_id"]: r for r in references}
    for run in args.runs:
        manifest = json.loads((run / "manifest.json").read_text())
        config = manifest["configuration"]
        if manifest["status"] != "completed" or config["split"] != "development":
            raise ValueError("Only completed development runs are accepted")
        rows = read_jsonl(run / "Coordinator.jsonl")
        if len(rows) != manifest["rows"]:
            raise ValueError("Incomplete predictions")
        for row in rows:
            identifier = row["input"]["annotation_id"]
            if (
                row["input"] != source_by_id[identifier]
                or row["expected"] != gold_by_id[identifier]
                or row["input"]["patient_id"] not in splits["development"]
            ):
                raise ValueError("Run is not bound to the frozen development data")
        if len({r["input"]["annotation_id"] for r in rows}) != len(rows):
            raise ValueError("Duplicate predictions")
        key = config["model"]
        if key in systems:
            raise ValueError("Model names must be unique")
        systems[key] = rows
        configs.append(config)
        breakdown[key], items = error_queue(rows)
        queue.extend({"model": key, **item} for item in items)
    if configs:
        controlled = (
            "selection_hash",
            "prompt_hash",
            "temperature",
            "max_tokens",
            "provider_timeout_seconds",
            "provider_retries",
            "repair_limit",
            "engine_source_hash",
            "adapter_source_hash",
        )
        if any(any(c[k] != configs[0][k] for k in controlled) for c in configs[1:]):
            raise ValueError("Comparison settings differ beyond model choice")
        selections = [
            sorted(r["input"]["annotation_id"] for r in rs) for rs in systems.values()
        ]
        if any(s != selections[0] for s in selections[1:]):
            raise ValueError("Models must assess identical cases")
    args.output.mkdir(parents=True, exist_ok=False)
    audit = development_audit(inputs, references, splits)
    (args.output / "source-audit.json").write_text(json.dumps(audit, indent=2))
    (args.output / "error-breakdown.json").write_text(json.dumps(breakdown, indent=2))
    (args.output / "source-review.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in queue)
    )
    evaluated = len(next(iter(systems.values()))) if systems else 0
    provenance = {
        "split": "development",
        "dataset_manifest_hash": digest(source),
        "source_cases": audit["cases"],
        "evaluated_cases_per_model": evaluated,
        "development_cases_not_evaluated": audit["cases"] - evaluated,
        "runs": [
            {
                "path": str(run),
                "manifest_hash": digest(
                    json.loads((run / "manifest.json").read_text())
                ),
            }
            for run in args.runs
        ],
        "settings": configs,
        "scope": "Automated error triage requires source review. No test or "
        "validation patients were selected for model comparison.",
    }
    (args.output / "study-manifest.json").write_text(json.dumps(provenance, indent=2))
    if systems:
        summarize(systems, args.output)
        if args.pricing:
            pricing = json.loads(args.pricing.read_text())
            costs = {
                name: token_cost(rs, pricing[name]) for name, rs in systems.items()
            }
            (args.output / "cost-estimates.json").write_text(
                json.dumps(costs, indent=2)
            )
    print(
        json.dumps(
            {"output": str(args.output), "source": audit, "errors": breakdown}, indent=2
        )
    )


if __name__ == "__main__":
    main()
