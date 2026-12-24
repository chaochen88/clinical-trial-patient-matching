"""Recorded evaluations cannot omit cases or leak answers into application calls."""

import json

import pytest

from clinical_trial_patient_matching.domain.identity import digest
from evaluations.experiments import run_evaluation as screening
from evaluations.experiments.assessment_adapter import run_coordinator_case


def test_recorded_evaluation_uses_frozen_inputs_without_provider_calls(
    tmp_path, monkeypatch
):
    case = {
        "annotation_id": 1,
        "patient_id": "synthetic-evaluation",
        "note": "0. Active infection is documented.",
        "trial_id": "NCT00000001",
        "criterion_type": "exclusion",
        "criterion_text": "Active infection",
    }

    def recorded(context, feedback):
        fact = context["facts"][0]
        return {
            "status": "met",
            "predicate_truth": "true",
            "evidence_state": "supported",
            "citations": [{"fact_id": fact["fact_id"], "quote": fact["quote"]}],
            "reason": "Explicit source statement.",
        }

    reference = {"annotation_id": 1, "status": "met", "sentences": [0]}
    prediction = run_coordinator_case(case, interpreter=recorded)
    row = {"input": case, "expected": reference, "prediction": prediction}
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    for name, rows in [("inputs", [case]), ("references", [reference])]:
        (dataset / f"{name}.jsonl").write_text(
            "".join(json.dumps(item) + "\n" for item in rows)
        )
    (dataset / "manifest.json").write_text(
        json.dumps(
            {"input_hash": digest([case]), "reference_hash": digest([reference])}
        )
    )
    (dataset / "splits.json").write_text(
        json.dumps({"validation": [case["patient_id"]]})
    )
    predictions = tmp_path / "predictions.jsonl"
    predictions.write_text(json.dumps(row) + "\n")

    def forbidden(*args, **kwargs):
        pytest.fail("Recorded evaluation must not invoke a provider")

    monkeypatch.setattr(screening, "run_coordinator_case", forbidden)
    output = tmp_path / "report"
    monkeypatch.setattr(
        "sys.argv",
        [
            "evaluate",
            "--dataset",
            str(dataset),
            "--predictions",
            str(predictions),
            "--output",
            str(output),
        ],
    )
    screening.main()
    assert json.loads((output / "manifest.json").read_text())["status"] == "completed"
    assert (
        json.loads((output / "metrics.json").read_text())["Coordinator"]["accuracy"]
        == 1
    )
    with pytest.raises(ValueError, match="Missing predictions"):
        screening.validate_rows([], [case], {1: reference})
    with pytest.raises(ValueError, match="frozen input"):
        screening.validate_rows(
            [{**row, "expected": {**reference, "status": "unknown"}}],
            [case],
            {1: reference},
        )
