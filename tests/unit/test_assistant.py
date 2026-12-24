"""Patient isolation and evidence grounding without external model calls."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clinical_trial_patient_matching.api.assistant_routes import mount_assistant
from clinical_trial_patient_matching.application.patient_assistant import (
    Question,
    ask,
    load_patient,
)
from clinical_trial_patient_matching.patients.profiles import (
    Claim,
    Record,
    build_profile,
    linked_fact,
)


def profile(patient="patient-a"):
    facts = []
    for day, value in [(1, 7.2), (2, 8.1)]:
        quote = f"HbA1c: {value}%"
        record = Record(
            patient_id=patient, dataset="Synthea", record_id=f"lab-{day}", text=quote
        )
        claim = Claim(
            concept="HbA1c",
            value=value,
            unit="%",
            assertion="affirmed",
            experiencer="patient",
            clinical_time=datetime(2021, 1, day, tzinfo=UTC),
            time_context="record date",
            quote=quote,
        )
        facts.append(linked_fact(record, claim, {"resourceType": "Observation"}))
    return build_profile([], None, {}, structured_facts=facts)


def test_latest_records_and_no_paid_calls():
    result = ask(profile(), Question(question="What was their latest HbA1c?"))
    assert result["mode"] == "records"
    assert [e["value"] for e in result["evidence"]] == [8.1, 7.2]
    assert result["evidence"][0]["record_id"] == "lab-2"
    assert result["profile_version"]


def test_missing_evidence_is_not_negative_diagnosis():
    result = ask(
        profile(),
        Question(question="Does this patient have melanoma?", use_ai=True),
        invoke=lambda _: pytest.fail("No model call expected"),
    )
    assert result["evidence"] == []
    assert "No matching evidence" in result["message"]


def test_ai_answer_citations_are_validated():
    patient = profile()

    def invoke(messages):
        context = json.loads(messages[1][1])
        assert context["patient_id"] == "patient-a"
        evidence = context["evidence"][0]
        return {
            "statements": [
                {
                    "text": "Latest supplied HbA1c is 8.1%.",
                    "evidence_ids": [evidence["id"]],
                }
            ]
        }

    result = ask(patient, Question(question="latest HbA1c", use_ai=True), invoke=invoke)
    assert result["mode"] == "ai"
    with pytest.raises(ValueError, match="unavailable evidence"):
        ask(
            patient,
            Question(question="HbA1c", use_ai=True),
            invoke=lambda _: {
                "statements": [
                    {"text": "Fabricated", "evidence_ids": ["other-patient"]}
                ]
            },
        )


def test_patient_routes_scope_and_screening_context(tmp_path):
    directory = tmp_path / "patients/profiles"
    directory.mkdir(parents=True)
    patient = profile()
    (directory / "patient-a.json").write_text(patient.model_dump_json())
    (directory.parent / "documents.jsonl").write_text(
        json.dumps({"patient_id": "patient-a"}) + "\n"
    )
    service = SimpleNamespace(
        data=tmp_path, get=lambda _: {"reports": [{"patient_id": "patient-b"}]}
    )
    app = FastAPI()
    mount_assistant(app, service)
    client = TestClient(app)
    assert client.get("/api/assistant/patients").json()["patients"] == ["patient-a"]
    endpoint = "/api/assistant/patients/patient-a/questions"
    assert client.post(endpoint, json={"question": "EHR summary"}).status_code == 200
    assert (
        client.post(
            endpoint, json={"question": "why excluded?", "job_id": "other"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/assistant/patients/patient-b/questions", json={"question": "summary"}
        ).status_code
        == 404
    )
    assert client.post(endpoint, json={"question": ""}).status_code == 422
    with pytest.raises(KeyError):
        load_patient(tmp_path, "../patient-a")


def test_summary_deduplicates_and_screening_evidence():
    result = ask(
        profile(),
        Question(question="EHR summary"),
        report={
            "results": [
                {
                    "criterion_id": "inclusion-1",
                    "reason": "Insufficient evidence",
                    "status": "unknown",
                }
            ]
        },
    )
    assert len(result["evidence"]) == 2
    assert result["evidence"][1]["id"] == "screening:inclusion-1"
