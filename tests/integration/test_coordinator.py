"""Real job storage and API/export tests with deterministic retrieval, no paid calls."""

import csv
import io
import os
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from clinical_trial_patient_matching.api.app import create_app
from clinical_trial_patient_matching.assessment.engine import Criterion, Trial
from clinical_trial_patient_matching.domain.criteria import Rule
from clinical_trial_patient_matching.infrastructure.environment import load_environment
from clinical_trial_patient_matching.infrastructure.review_store import ReviewStore
from clinical_trial_patient_matching.patients.profiles import (
    Claim,
    Record,
    build_profile,
    linked_fact,
)
from clinical_trial_patient_matching.retrieval.documents import build_document
from clinical_trial_patient_matching.workers.screening_jobs import (
    CoordinatorStore,
    ScreeningRequest,
    export_csv,
    run_job,
    screening_outcome,
)

CUTOFF = datetime(2021, 1, 13, tzinfo=UTC)
TRIAL_ID = "NCT00000001"


@pytest.mark.parametrize("kind", ["inclusion", "exclusion"])
@pytest.mark.parametrize("evidence", ["missing", "conflicting"])
def test_uncertain_criteria_are_never_cleared(kind, evidence):
    result = {
        "criterion_type": kind,
        "status": "unknown",
        "evidence_state": evidence,
        "processing_status": "complete",
        "screening_outcome": "assumed_pass",
    }
    assert screening_outcome(result) == "unknown"


@pytest.mark.parametrize(
    ("kind", "status", "expected"),
    [
        ("inclusion", "met", "pass"),
        ("inclusion", "not_met", "fail"),
        ("exclusion", "met", "fail"),
        ("exclusion", "not_met", "pass"),
        ("exclusion", "not_applicable", "not_applicable"),
    ],
)
def test_screening_truth_and_processing_failure(kind, status, expected):
    result = {
        "criterion_type": kind,
        "status": status,
        "processing_status": "complete",
    }
    assert screening_outcome(result) == expected
    result["processing_status"] = "failed"
    assert screening_outcome(result) == "unknown"


@pytest.fixture
def service(tmp_path):
    load_environment()
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set TEST_DATABASE_URL for PostgreSQL API tests")
    assert dsn != os.getenv("DATABASE_URL")
    record = Record(
        patient_id="coordinator-fixture",
        dataset="synthetic",
        record_id="r1",
        text="BMI 29 kg/m2",
        available_time=CUTOFF,
    )
    claim = Claim(
        concept="BMI",
        value=29,
        unit="kg/m2",
        assertion="affirmed",
        experiencer="patient",
        clinical_time=CUTOFF,
        time_context="dated observation",
        quote=record.text,
    )
    profile = build_profile(
        [],
        None,
        {"provider": "synthetic"},
        [linked_fact(record, claim, {"text": record.text})],
    )
    rule = Rule(
        kind="range",
        source_bullet_id="inclusion-1",
        criterion_type="inclusion",
        source_quote="BMI 27-36",
        concept="BMI",
        lower=27,
        upper=36,
        lower_inclusive=True,
        upper_inclusive=True,
        unit="kg/m2",
    )
    trial = Trial(
        trial_id=TRIAL_ID,
        trial_version="test-v1",
        source_reference="synthetic",
        criteria=[
            Criterion(
                criterion_id="inclusion-1",
                criterion_type="inclusion",
                predicate="BMI 27-36",
                rule=rule,
                reviewed_mapping=True,
            )
        ],
    )
    profiles = tmp_path / "data/patients/profiles"
    profiles.mkdir(parents=True)
    (profiles / f"{profile.patient_id}.json").write_text(profile.model_dump_json())
    (profiles.parent / "documents.jsonl").write_text(
        build_document(profile, CUTOFF).model_dump_json()
    )
    trials = tmp_path / "data/trials"
    trials.mkdir()
    (trials / f"{TRIAL_ID}-trial.json").write_text(trial.model_dump_json())
    service = CoordinatorStore(ReviewStore(dsn), root=tmp_path)
    service.setup()
    with service.store.connection() as conn:
        conn.execute(
            "DELETE FROM screening.coordinator_jobs WHERE spec->>'trial_id'=%s",
            (TRIAL_ID,),
        )
    yield service
    with service.store.connection() as conn:
        conn.execute(
            "DELETE FROM screening.coordinator_jobs WHERE spec->>'trial_id'=%s",
            (TRIAL_ID,),
        )


@pytest.fixture
def client(service, monkeypatch):
    import clinical_trial_patient_matching.api.screening_routes as routes

    monkeypatch.setattr(routes, "CoordinatorStore", lambda store: service)
    return TestClient(create_app(service.store))


def run_fixture(service, job_id):
    run_job(service, job_id, retriever=lambda *args: [("coordinator-fixture", CUTOFF)])


def spec():
    return ScreeningRequest(trial_id=TRIAL_ID, trial_source="snapshot", langfuse=False)


def test_start_progress_results_csv_and_persistent_reload(client, service):
    catalog = client.get("/api/coordinator/catalog").json()
    assert catalog["databases"][0]["patients"] == 1
    response = client.post("/api/coordinator/jobs", json=spec().model_dump())
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    queued = client.get(f"/api/coordinator/jobs/{job_id}").json()
    assert all(step["detail"] for step in queued["steps"])
    assert client.get(f"/api/coordinator/jobs/{job_id}/results.csv").status_code == 409
    run_fixture(service, job_id)
    row = client.get(f"/api/coordinator/jobs/{job_id}").json()
    assert row["status"] == "completed"
    assert row["processed"] == row["total"] == 1
    assert all(step["status"] == "complete" for step in row["steps"])
    assert all(step["activities"] for step in row["steps"])
    assert any(
        "1 inclusion" in event["message"] for event in row["steps"][0]["activities"]
    )
    assert any(
        "during import" in event["message"] for event in row["steps"][1]["activities"]
    )
    assert any(
        "reviewed Python rules" in event["message"]
        for event in row["steps"][3]["activities"]
    )
    assert "CSV export is ready" in row["steps"][4]["detail"]
    assert row["reports"][0]["results"][0]["screening_outcome"] == "pass"
    restored = CoordinatorStore(service.store, service.root).get(job_id)
    assert restored["reports"] == row["reports"]
    assert restored["steps"] == row["steps"]
    csv_response = client.get(f"/api/coordinator/jobs/{job_id}/results.csv")
    assert csv_response.status_code == 200
    records = list(
        csv.DictReader(io.StringIO(csv_response.content.decode("utf-8-sig")))
    )
    assert records[0]["patient_id"] == "coordinator-fixture"
    assert records[0]["clinical_status"] == "met"
    assert "attachment" in csv_response.headers["content-disposition"]


def test_progress_is_bounded_deduplicated_and_stops_on_cancellation(service):
    from clinical_trial_patient_matching.workers.screening_jobs import JobCancelled

    job_id = service.create(spec())
    for index in range(12):
        service.record_progress(job_id, 3, f"Activity {index}")
    service.record_progress(job_id, 3, "Activity 11")
    stage = service.get(job_id)["steps"][3]
    assert len(stage["activities"]) == 8
    assert stage["activities"][0]["message"] == "Activity 4"
    assert stage["detail"] == "Activity 11"
    assert all(
        datetime.fromisoformat(event["at"]).tzinfo for event in stage["activities"]
    )
    service.cancel(job_id)
    with pytest.raises(JobCancelled):
        service.record_progress(job_id, 3, "Must not be published")
    assert service.get(job_id)["steps"][3] == stage


def test_progress_reports_real_ai_interpretation_without_source_text(
    service, monkeypatch
):
    import clinical_trial_patient_matching.workers.screening_jobs as coordinator

    trial_path = service.data / "trials" / f"{TRIAL_ID}-trial.json"
    trial = Trial.model_validate_json(trial_path.read_text())
    trial.criteria = [
        Criterion(
            criterion_id="narrative-1",
            criterion_type="inclusion",
            predicate="Can provide informed consent",
        )
    ]
    trial_path.write_text(trial.model_dump_json())
    calls = []

    def interpret(context, feedback):
        calls.append(context)
        return {
            "status": "unknown",
            "predicate_truth": "unknown",
            "evidence_state": "missing",
            "citations": [],
            "reason": "Consent evidence is not documented.",
            "follow_up": "Request documented consent ability.",
        }

    monkeypatch.setenv("ANTHROPIC_MODEL", "progress-test-model")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private-test-credential")
    monkeypatch.setattr(coordinator, "anthropic_interpreter", lambda model: interpret)
    request = spec().model_copy(update={"live_llm": True})
    job_id = service.create(request)
    run_fixture(service, job_id)
    row = service.get(job_id)
    assert calls and row["status"] == "completed"
    activities = row["steps"][3]["activities"]
    assert any(
        "progress-test-model: interpreting patient evidence" in event["message"]
        for event in activities
    )
    assert all(
        "BMI 29" not in event["message"]
        and "private-test-credential" not in event["message"]
        for event in activities
    )


def test_invalid_inputs_and_duplicate_active_run(client):
    for invalid in (
        {"database": "unsupported"},
        {"trial_id": "../../.env"},
        {"patient_limit": 200},
    ):
        payload = {**spec().model_dump(), **invalid}
        assert client.post("/api/coordinator/jobs", json=payload).status_code == 422
    assert (
        client.post("/api/coordinator/jobs", json=spec().model_dump()).status_code
        == 202
    )
    response = client.post("/api/coordinator/jobs", json=spec().model_dump())
    assert response.json()["reused"]
    assert response.json()["status"] == "queued"


def test_cancel_prevents_publication(client, service):
    job_id = client.post("/api/coordinator/jobs", json=spec().model_dump()).json()[
        "job_id"
    ]
    assert client.post(f"/api/coordinator/jobs/{job_id}/cancel").status_code == 200
    run_fixture(service, job_id)
    row = service.get(job_id)
    assert row["status"] == "cancelled" and not row["reports"]


def test_unknown_run_and_spreadsheet_formula_protection(client, service):
    assert client.get("/api/coordinator/jobs/unknown-id").status_code == 404
    job_id = service.create(spec())
    run_fixture(service, job_id)
    row = service.get(job_id)
    row["reports"][0]["results"][0]["reason"] = '=HYPERLINK("example")'
    rows = list(csv.DictReader(io.StringIO(export_csv(row).lstrip("\ufeff"))))
    assert rows[0]["reason"].startswith("'=")


def test_worker_failure_preserves_failed_status(service):
    job_id = service.create(spec())

    def broken(*args):
        raise TimeoutError("synthetic retrieval failure")

    with pytest.raises(TimeoutError):
        run_job(service, job_id, retriever=broken)
    row = service.get(job_id)
    assert row["status"] == "failed" and row["error"] == "TimeoutError"
    assert row["steps"][2]["status"] == "failed"


def test_terminal_run_is_not_replayed(service):
    job_id = service.create(spec())
    run_fixture(service, job_id)
    run_job(service, job_id, retriever=lambda *args: pytest.fail("terminal replay"))
    assert len(service.get(job_id)["reports"]) == 1


def test_historical_assumed_pass_is_unresolved_in_api_and_csv(client, service):
    job_id = service.create(spec())
    run_fixture(service, job_id)
    reports = service.get(job_id)["reports"]
    result = reports[0]["results"][0]
    result.update(
        criterion_type="exclusion",
        status="unknown",
        evidence_state="missing",
        screening_outcome="assumed_pass",
    )
    service.update(job_id, reports=reports)
    row = client.get(f"/api/coordinator/jobs/{job_id}").json()
    assert row["reports"][0]["results"][0]["screening_outcome"] == "unknown"
    response = client.get(f"/api/coordinator/jobs/{job_id}/results.csv")
    records = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert records[0]["clinical_status"] == "unknown"
    assert records[0]["screening_outcome"] == "unknown"


def test_queue_recovery_and_reuse(service):
    from clinical_trial_patient_matching.workers.queue_worker import consume

    first = service.create(spec())
    other = service.create(spec().model_copy(update={"patient_limit": 1}))
    assert first != other
    service.update(first, status="running")
    assert consume(service, run_fixture)
    assert service.submit(spec()) == (first, "completed", True)
    assert service.submit(spec(), True)[0] != first
    assert consume(service, run_fixture)
    assert service.get(other)["status"] == "completed"


def test_production_access(monkeypatch, service):
    monkeypatch.setenv("SCREENING_ENV", "production")
    monkeypatch.setenv("ADMIN_PASSWORD", "a" * 32)
    monkeypatch.setenv("COORDINATOR_PASSWORD", "c" * 32)
    monkeypatch.setenv("SITE_ORIGIN", "https://demo.example")
    client = TestClient(create_app(service.store), base_url="https://demo.example")
    assert client.get("/").url.path == "/login"
    assert (
        client.post(
            "/login",
            headers={"Origin": "https://demo.example"},
            json={"username": "coordinator", "password": "c" * 32},
        ).status_code
        == 200
    )
    assert client.get("/").status_code == 200
    assert client.get("/runs").status_code == 403
    assert client.post("/api/coordinator/jobs").status_code == 403
    key = service.create(spec())
    assert client.get("/api/coordinator/jobs/" + key).status_code == 404
