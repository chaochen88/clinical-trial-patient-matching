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
        facts.append(linked_fact(record, claim, {"text": quote}))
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
        return {"evidence_ids": [evidence["id"]]}

    result = ask(patient, Question(question="latest HbA1c", use_ai=True), invoke=invoke)
    assert result["mode"] == "ai"
    assert "8.1%" in result["statements"][0]["text"]
    assert "2021-01-02" in result["statements"][0]["text"]
    with pytest.raises(ValueError, match="unavailable evidence"):
        ask(
            patient,
            Question(question="HbA1c", use_ai=True),
            invoke=lambda _: {"evidence_ids": ["other-patient"]},
        )


def select_first(messages):
    first = json.loads(messages[1][1])["evidence"][0]
    return {"evidence_ids": [first["id"]]}


def test_valid_citation_cannot_smuggle_a_false_value():
    def fabricate(messages):
        return {**select_first(messages), "text": "Latest HbA1c is 99%."}

    with pytest.raises(ValueError, match="extra_forbidden"):
        ask(profile(), Question(question="HbA1c", use_ai=True), invoke=fabricate)


def test_stale_measurement_withheld_and_duplicates_collapsed():
    patient = profile()
    older, newer = [f.fact_id for f in patient.facts]
    question = Question(question="latest HbA1c", use_ai=True)
    result = ask(
        patient, question, invoke=lambda _: {"evidence_ids": [older, newer, newer]}
    )
    assert [s["evidence_ids"] for s in result["statements"]] == [[newer]]
    result = ask(patient, question, invoke=lambda _: {"evidence_ids": [older]})
    assert not result["statements"]


@pytest.mark.parametrize(
    "subject,assertion,quote,expected",
    [
        ("family", "affirmed", "Father had diabetes", "Family history"),
        ("patient", "negated", "No diabetes", "negated"),
        ("patient", "possible", "Possible diabetes", "possible"),
    ],
)
def test_narrative_qualifiers_preserved(subject, assertion, quote, expected):
    record = Record(patient_id="p", dataset="Synthea", record_id="n", text=quote)
    claim = Claim(
        concept="diabetes",
        assertion=assertion,
        experiencer=subject,
        quote=quote,
        time_context="historical",
    )
    fact = linked_fact(record, claim, {"text": quote})
    patient = build_profile([], None, {}, structured_facts=[fact])
    result = ask(
        patient, Question(question="diabetes", use_ai=True), invoke=select_first
    )
    text = result["statements"][0]["text"]
    assert expected in text and quote in text and "date unknown" in text


def test_structured_value_and_conflict_warning():
    raw = {"resourceType": "Observation", "valueQuantity": {"value": 8.1}}
    quote = json.dumps(raw, sort_keys=True)
    record = Record(patient_id="p", dataset="Synthea", record_id="lab", text=quote)
    claim = Claim(
        concept="HbA1c",
        value=8.1,
        unit="%",
        assertion="affirmed",
        experiencer="patient",
        quote=quote,
        time_context="lab",
        clinical_time=datetime(2021, 1, 2, tzinfo=UTC),
    )
    fact = linked_fact(record, claim, raw, "final")
    patient = build_profile([], None, {}, structured_facts=[fact])
    question = Question(question="HbA1c", use_ai=True)
    text = ask(patient, question, invoke=select_first)["statements"][0]["text"]
    assert "HbA1c 8.1 %" in text and "2021-01-02" in text
    patient.conflicts = [[fact.fact_id, "another-result"]]
    text = ask(patient, question, invoke=select_first)["statements"][0]["text"]
    assert "Conflicting" in text and "8.1" not in text


@pytest.mark.parametrize(
    "field,value", [("patient_id", "other"), ("value", 99.0), ("quote", "invented")]
)
def test_tampered_fact_blocked_before_model_call(field, value):
    patient = profile()
    setattr(patient.facts[-1], field, value)
    with pytest.raises(ValueError):
        ask(
            patient,
            Question(question="HbA1c", use_ai=True),
            invoke=lambda _: pytest.fail("Unexpected model call"),
        )


def test_screening_scope_and_exclusion_polarity():
    patient = profile()
    question = Question(question="exclusion", use_ai=True)
    criterion = dict(
        criterion_id="ex-1",
        criterion_type="exclusion",
        predicate="Criterion A",
        verified=True,
        status="met",
        processing_status="complete",
        attempts=[{"response": "private attempt"}],
    )
    report = {"profile_version": patient.profile_version, "results": [criterion]}
    result = ask(patient, question, report, invoke=select_first)
    assert "private attempt" not in result["evidence"][0]["quote"]
    assert "(fail)" in result["statements"][0]["text"]
    criterion["verified"] = False
    result = ask(patient, question, report, invoke=select_first)
    assert "Requires coordinator review" in result["statements"][0]["text"]
    report["profile_version"] = "older-profile"
    with pytest.raises(ValueError, match="do not match"):
        ask(patient, question, report, invoke=select_first)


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
