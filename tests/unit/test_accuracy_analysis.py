"""Development triage preserves uncertainty and never claims adjudication."""

import json

import pytest

from clinical_trial_patient_matching.domain.identity import digest
from evaluations.error_analysis.accuracy import (
    development_audit,
    error_queue,
    main,
    token_cost,
)


def row(status="unknown", expected="not_met", processing="complete"):
    return {
        "input": {
            "annotation_id": 1,
            "patient_id": "development-patient",
            "criterion_type": "exclusion",
            "criterion_text": "Prior treatment within 2 months or surgery",
            "note": "0. Treatment history is unavailable.",
        },
        "expected": {"annotation_id": 1, "status": expected, "sentences": []},
        "prediction": {
            "status": status,
            "processing_status": processing,
            "reason": "Missing history",
            "sentences": [],
            "input_tokens": 1000,
            "output_tokens": 100,
            "calls_without_usage": 0,
        },
    }


def test_policy_disagreement_is_a_review_question_not_missing_evidence_proof():
    counts, items = error_queue([row()])
    assert counts["error_counts"] == {"evidence_gap_or_absence_policy_disagreement": 1}
    assert items[0]["reviewed_cause"] is None
    assert items[0]["review_status"] == "pending_source_review"
    assert not items[0]["expert_evidence"]


@pytest.mark.parametrize(
    ("status", "expected", "processing", "category"),
    [
        ("unknown", "unknown", "failed", "processing_failure"),
        ("unknown", "not_applicable", "complete", "applicability_disagreement"),
        ("unknown", "met", "complete", "unresolved_reference_positive"),
        ("not_met", "unknown", "complete", "decisive_predicate_disagreement"),
    ],
)
def test_failure_categories(status, expected, processing, category):
    counts, _ = error_queue([row(status, expected, processing)])
    assert counts["error_counts"] == {category: 1}


def test_audit_excludes_held_out_patients_and_flags_overlapping_features():
    item = row()
    heldout = {**item["input"], "annotation_id": 2, "patient_id": "test-patient"}
    audit = development_audit(
        [item["input"], heldout],
        [item["expected"]],
        {"development": ["development-patient"]},
    )
    assert audit["cases"] == 1
    assert audit["overlapping_source_features"]["numeric_predicate"] == 1
    assert audit["overlapping_source_features"]["compound_predicate"] == 1


def test_unreported_usage_never_becomes_zero_total_cost():
    item = row()
    pricing = {"input_per_million": 1, "output_per_million": 5}
    assert token_cost([item], pricing)["estimated_standard_cost_usd"] == 0.0015
    item["prediction"]["calls_without_usage"] = 1
    result = token_cost([item], pricing)
    assert result["estimated_standard_cost_usd"] is None
    assert result["known_usage_standard_cost_usd"] == 0.0015


def test_comparison_refuses_changed_prompt_before_writing_report(tmp_path, monkeypatch):
    item = row()
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    for name, payload in (
        ("inputs.jsonl", json.dumps(item["input"]) + "\n"),
        ("references.jsonl", json.dumps(item["expected"]) + "\n"),
        ("splits.json", json.dumps({"development": ["development-patient"]})),
        (
            "manifest.json",
            json.dumps(
                {
                    "input_hash": digest([item["input"]]),
                    "reference_hash": digest([item["expected"]]),
                }
            ),
        ),
    ):
        (dataset / name).write_text(payload)
    runs = []
    for model in ("baseline", "stronger"):
        run = tmp_path / model
        run.mkdir()
        config = dict.fromkeys(
            (
                "selection_hash",
                "temperature",
                "max_tokens",
                "provider_timeout_seconds",
                "provider_retries",
                "repair_limit",
                "engine_source_hash",
                "adapter_source_hash",
            ),
            "same",
        )
        config.update(model=model, split="development", prompt_hash=model)
        (run / "manifest.json").write_text(
            json.dumps(
                {
                    "configuration": config,
                    "status": "completed",
                    "rows": 1,
                }
            )
        )
        (run / "Coordinator.jsonl").write_text(json.dumps(item) + "\n")
        runs.append(str(run))
    output = tmp_path / "report"
    monkeypatch.setattr(
        "sys.argv",
        [
            "analysis",
            "--dataset",
            str(dataset),
            "--runs",
            *runs,
            "--output",
            str(output),
        ],
    )
    with pytest.raises(ValueError, match="settings differ"):
        main()
    assert not output.exists()
