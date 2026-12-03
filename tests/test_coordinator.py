"""Real job storage and API/export tests with deterministic retrieval, no paid calls."""

import csv
import io
import os
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from clinical_trial_patient_matching.assessment import Criterion, Trial
from clinical_trial_patient_matching.coordinator import (
    CoordinatorStore,
    ScreeningRequest,
    export_csv,
    run_job,
)
from clinical_trial_patient_matching.criteria import Rule
from clinical_trial_patient_matching.patients import (
    Claim,
    Record,
    build_profile,
    linked_fact,
)
from clinical_trial_patient_matching.review_api import create_app
from clinical_trial_patient_matching.review_cli import load_environment
from clinical_trial_patient_matching.review_store import ReviewStore
from clinical_trial_patient_matching.search_documents import build_document

CUTOFF = datetime(2021, 1, 13, tzinfo=UTC)
TRIAL_ID = "NCT00000001"


@pytest.fixture
def service(tmp_path):
    load_environment()
    dsn = os.getenv("CLASS8_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set CLASS8_TEST_DATABASE_URL for PostgreSQL API tests")
    assert dsn != os.getenv("CLASS8_DATABASE_URL")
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
    profiles = tmp_path / "data/class5/profiles"
    profiles.mkdir(parents=True)
    (profiles / f"{profile.patient_id}.json").write_text(profile.model_dump_json())
    (profiles.parent / "documents.jsonl").write_text(
        build_document(profile, CUTOFF).model_dump_json()
    )
    trials = tmp_path / "data/class6"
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
    import clinical_trial_patient_matching.coordinator_api as routes

    monkeypatch.setattr(routes, "CoordinatorStore", lambda store: service)
    monkeypatch.setattr(service, "launch", lambda job_id: None)
    return TestClient(create_app(service.store))


def run_fixture(service, job_id):
    run_job(service, job_id, retriever=lambda *args: [("coordinator-fixture", CUTOFF)])


def spec():
    return ScreeningRequest(trial_id=TRIAL_ID, langfuse=False)


def test_start_progress_results_csv_and_persistent_reload(client, service):
    catalog = client.get("/api/coordinator/catalog").json()
    assert catalog["databases"][0]["patients"] == 1
    response = client.post("/api/coordinator/jobs", json=spec().model_dump())
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert client.get(f"/api/coordinator/jobs/{job_id}/results.csv").status_code == 409
    run_fixture(service, job_id)
    row = client.get(f"/api/coordinator/jobs/{job_id}").json()
    assert row["status"] == "completed"
    assert row["processed"] == row["total"] == 1
    assert all(step["status"] == "complete" for step in row["steps"])
    assert row["reports"][0]["results"][0]["screening_outcome"] == "pass"
    restored = CoordinatorStore(service.store, service.root).get(job_id)
    assert restored["reports"] == row["reports"]
    csv_response = client.get(f"/api/coordinator/jobs/{job_id}/results.csv")
    assert csv_response.status_code == 200
    records = list(
        csv.DictReader(io.StringIO(csv_response.content.decode("utf-8-sig")))
    )
    assert records[0]["patient_id"] == "coordinator-fixture"
    assert records[0]["clinical_status"] == "met"
    assert "attachment" in csv_response.headers["content-disposition"]


def test_invalid_inputs_and_duplicate_active_run(client):
    for invalid in (
        {"database": "mimic"},
        {"trial_id": "../../.env"},
        {"patient_limit": 200},
    ):
        payload = {**spec().model_dump(), **invalid}
        assert client.post("/api/coordinator/jobs", json=payload).status_code == 422
    assert (
        client.post("/api/coordinator/jobs", json=spec().model_dump()).status_code
        == 202
    )
    assert (
        client.post("/api/coordinator/jobs", json=spec().model_dump()).status_code
        == 409
    )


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
