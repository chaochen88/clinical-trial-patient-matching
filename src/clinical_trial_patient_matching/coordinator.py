"""Local coordinator jobs: PostgreSQL trials, Synthea retrieval and screening."""

import argparse
import csv
import io
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, field_validator

from clinical_trial_patient_matching.assessment import (
    Criterion,
    ScreeningReport,
    Trial,
    aggregate,
    anthropic_interpreter,
    assess,
)
from clinical_trial_patient_matching.criteria import Rule
from clinical_trial_patient_matching.extraction import bullets, digest
from clinical_trial_patient_matching.patients import Profile, StrictModel
from clinical_trial_patient_matching.review_cli import load_environment
from clinical_trial_patient_matching.review_store import ReviewConflict, ReviewStore

ROOT = Path(__file__).resolve().parents[2]
STEPS = [
    "Load trial",
    "Validate patient database",
    "Retrieve and rank patients",
    "Assess criteria",
    "Prepare results",
]
TERMINAL = {"completed", "failed", "cancelled"}


class ScreeningRequest(StrictModel):
    database: str = "synthea"
    trial_source: str = "snapshot"
    trial_id: str = Field(pattern=r"^NCT\d{8}$")
    patient_limit: int = Field(default=5, ge=1, le=40)
    live_llm: bool = False
    langfuse: bool = True

    @field_validator("trial_id", mode="before")
    @classmethod
    def normalize_trial(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("database")
    @classmethod
    def allowed_database(cls, value):
        if value != "synthea":
            raise ValueError("Only the prepared Synthea database is enabled")
        return value

    @field_validator("trial_source")
    @classmethod
    def allowed_source(cls, value):
        if value not in {"snapshot", "postgresql"}:
            raise ValueError("Unknown trial database")
        return value


def screening_outcome(result):
    if result["processing_status"] != "complete":
        return "unknown"
    status, kind = result["status"], result["criterion_type"]
    if (
        status == "unknown"
        and kind == "exclusion"
        and result["evidence_state"] == "missing"
    ):
        return "assumed_pass"
    if status in {"met", "not_met"}:
        passed = status == ("not_met" if kind == "exclusion" else "met")
        return "pass" if passed else "fail"
    return status


class CoordinatorStore:
    def __init__(self, store, root=ROOT):
        self.store, self.root = store, Path(root)

    def setup(self):
        with self.store.connection() as conn:
            conn.execute("CREATE SCHEMA IF NOT EXISTS screening")
            conn.execute("""CREATE TABLE IF NOT EXISTS screening.coordinator_jobs (
                job_id text PRIMARY KEY, spec jsonb NOT NULL,
                status text NOT NULL DEFAULT 'queued',
                steps jsonb NOT NULL, message text NOT NULL DEFAULT 'Queued',
                processed integer NOT NULL DEFAULT 0,
                total integer NOT NULL DEFAULT 0,
                reports jsonb NOT NULL DEFAULT '[]',
                cancel_requested boolean NOT NULL DEFAULT false,
                error text, trace_url text, worker_pid integer,
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now())""")

    def catalog(self):
        documents = self.root / "data/class5/documents.jsonl"
        count = 0
        if documents.exists():
            with documents.open(encoding="utf-8") as stream:
                count = sum(bool(line.strip()) for line in stream)
        trials = []
        for path in sorted((self.root / "data/class6").glob("NCT*-trial.json")):
            trial = Trial.model_validate_json(path.read_text())
            title = trial.trial_id
            source = self.root / "data/class5/sources" / f"{trial.trial_id}.json"
            if source.exists():
                protocol = json.loads(source.read_text()).get("protocolSection", {})
                title = protocol.get("identificationModule", {}).get(
                    "briefTitle", title
                )
            trials.append({"trial_id": trial.trial_id, "title": title})
        return {
            "databases": [
                {
                    "id": "synthea",
                    "name": "Synthea · public synthetic patients",
                    "patients": count,
                    "available": count > 0,
                }
            ],
            "trials": trials,
            "live_available": bool(
                os.getenv("ANTHROPIC_API_KEY") and os.getenv("ANTHROPIC_MODEL")
            ),
            "tracing_available": all(
                os.getenv(k)
                for k in (
                    "LANGFUSE_PUBLIC_KEY",
                    "LANGFUSE_SECRET_KEY",
                    "LANGFUSE_BASE_URL",
                )
            ),
            "steps": STEPS,
        }

    def postgres_trials(self, query, trial_id=None):
        if len(query) > 160:
            raise ValueError("Search text is too long")
        with psycopg.connect(
            self.store.dsn,
            dbname="aact",
            connect_timeout=5,
            options="-c default_transaction_read_only=on",
        ) as conn:
            if trial_id:
                row = conn.execute(
                    "SELECT s.nct_id,s.brief_title,e.criteria,"
                    "e.minimum_age,e.maximum_age "
                    "FROM ctgov.studies s JOIN ctgov.eligibilities e USING(nct_id) "
                    "WHERE s.nct_id=%s",
                    (trial_id,),
                ).fetchone()
                if not row:
                    raise ValueError("Trial ID not found in PostgreSQL/AACT")
                return row
            rows = conn.execute(
                "SELECT nct_id,brief_title FROM ctgov.studies "
                "WHERE nct_id ILIKE %s OR brief_title ILIKE %s "
                "ORDER BY nct_id LIMIT 20",
                (f"%{query}%", f"%{query}%"),
            ).fetchall()
        return [{"trial_id": r[0], "title": r[1]} for r in rows]

    def load_trial(self, spec):
        path = self.root / "data/class6" / f"{spec.trial_id}-trial.json"
        if spec.trial_source == "snapshot":
            if not path.exists():
                raise ValueError(
                    "No prepared trial snapshot for this ID; choose PostgreSQL/AACT"
                )
            return Trial.model_validate_json(path.read_text())
        row = self.postgres_trials("", spec.trial_id)
        criteria = [
            Criterion(
                criterion_id=b["source_bullet_id"],
                criterion_type=b["criterion_type"],
                predicate=b["text"],
            )
            for b in bullets(row[2] or "")
            if b["criterion_type"]
        ]
        metadata = {
            k: v
            for k, v in zip(("minimumAge", "maximumAge"), row[3:], strict=True)
            if v
        }
        fields = None
        if row[3] and re.fullmatch(r"\d+ Years", row[3]):
            if row[4] and re.fullmatch(r"\d+ Years", row[4]):
                fields = {
                    "kind": "range",
                    "lower": float(row[3].split()[0]),
                    "upper": float(row[4].split()[0]),
                    "lower_inclusive": True,
                    "upper_inclusive": True,
                }
            elif not row[4] or row[4] == "N/A":
                fields = {
                    "kind": "threshold",
                    "operator": "ge",
                    "value": float(row[3].split()[0]),
                }
        if metadata:
            quote = json.dumps(metadata, sort_keys=True)
            rule = (
                Rule(
                    **fields,
                    source_bullet_id="metadata-age",
                    criterion_type="inclusion",
                    source_quote=quote,
                    concept="age",
                    unit="years",
                )
                if fields
                else None
            )
            criteria.append(
                Criterion(
                    criterion_id="metadata-age",
                    criterion_type="inclusion",
                    predicate=quote,
                    rule=rule,
                    reviewed_mapping=bool(rule),
                )
            )
        if not criteria:
            raise ValueError("Trial has no usable eligibility criteria")
        return Trial(
            trial_id=row[0],
            trial_version=digest(list(row)),
            source_reference="local PostgreSQL AACT snapshot",
            criteria=criteria,
        )

    def create(self, spec):
        self.setup()
        job_id = str(uuid4())
        if spec.live_llm and not self.catalog()["live_available"]:
            raise ValueError("Live LLM credentials/model are not configured")
        self.load_trial(spec)  # Validate before accepting paid/background work.
        if not self.catalog()["databases"][0]["available"]:
            raise ValueError("The prepared Synthea database is missing")
        with self.store.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(817401)")
            active = conn.execute(
                "SELECT job_id FROM screening.coordinator_jobs "
                "WHERE status IN ('queued','running') LIMIT 1"
            ).fetchone()
            if active:
                raise ReviewConflict("Another screening is active: " + active["job_id"])
            conn.execute(
                "INSERT INTO screening.coordinator_jobs(job_id,spec,steps) "
                "VALUES (%s,%s,%s)",
                (
                    job_id,
                    Jsonb(spec.model_dump()),
                    Jsonb([{"name": name, "status": "pending"} for name in STEPS]),
                ),
            )
        return job_id

    def get(self, job_id):
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT * FROM screening.coordinator_jobs WHERE job_id=%s", (job_id,)
            ).fetchone()
        if not row:
            raise KeyError(job_id)
        return row

    def update(self, job_id, **values):
        from psycopg import sql

        allowed = {
            "status",
            "steps",
            "message",
            "processed",
            "total",
            "reports",
            "cancel_requested",
            "error",
            "trace_url",
            "worker_pid",
        }
        if not set(values) <= allowed:
            raise ValueError("Invalid job field")
        assignments, params = [], []
        for key, value in values.items():
            assignments.append(sql.SQL("{}=%s").format(sql.Identifier(key)))
            params.append(Jsonb(value) if key in {"steps", "reports"} else value)
        with self.store.connection() as conn:
            conn.execute(
                sql.SQL(
                    "UPDATE screening.coordinator_jobs SET {}, "
                    "updated_at=now() WHERE job_id=%s"
                ).format(sql.SQL(",").join(assignments)),
                [*params, job_id],
            )

    def cancel(self, job_id):
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT status FROM screening.coordinator_jobs "
                "WHERE job_id=%s FOR UPDATE",
                (job_id,),
            ).fetchone()
            if not row:
                raise KeyError(job_id)
            if row["status"] in TERMINAL:
                raise ReviewConflict("This screening is already finished")
            conn.execute(
                "UPDATE screening.coordinator_jobs SET cancel_requested=true,"
                "message='Cancellation requested; finishing the active operation',"
                "updated_at=now() WHERE job_id=%s",
                (job_id,),
            )

    def launch(self, job_id):
        directory = self.root / "data/coordinator" / job_id
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "worker.log").open("ab") as log:
            try:
                process = subprocess.Popen(
                    [sys.executable, "-m", __name__, "--worker", job_id],
                    cwd=self.root,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                self.update(job_id, worker_pid=process.pid)
                threading.Thread(target=process.wait, daemon=True).start()
            except OSError:
                self.update(
                    job_id,
                    status="failed",
                    error="Unable to start worker",
                    message="Worker could not start",
                )
                raise


def retrieve_candidates(service, spec, trial, directory):
    from clinical_trial_patient_matching.retrieval import Models, TrialQuery, run
    from clinical_trial_patient_matching.search_documents import SearchDocument

    root = service.root
    documents = [
        SearchDocument.model_validate_json(line)
        for line in (root / "data/class5/documents.jsonl").read_text().splitlines()
        if line.strip()
    ]
    config = json.loads((root / "data/class5/models.json").read_text())
    query = TrialQuery(
        trial_id=trial.trial_id,
        source_hash=trial.trial_version,
        condition_terms=[
            c.predicate for c in trial.criteria if c.criterion_type == "inclusion"
        ][:2],
        inclusion_quotes=[
            c.predicate for c in trial.criteria if c.criterion_type == "inclusion"
        ],
        exclusion_checklist=[
            c.predicate for c in trial.criteria if c.criterion_type == "exclusion"
        ],
    )
    result = run(
        documents,
        query,
        Models(config["encoder_revision"], config["reranker_revision"]),
        directory / "retrieval",
        root / "data/class5/embeddings",
        shortlist_k=spec.patient_limit,
    )
    selected = [r for r in result["shortlist"] if r["selected"]]
    cutoffs = {d.patient_id: d.assessment_time for d in documents}
    return [(r["patient_id"], cutoffs[r["patient_id"]]) for r in selected]


class JobCancelled(Exception):
    pass


def run_job(service, job_id, retriever=retrieve_candidates):
    """Durable progress and reports; one external worker owns each job."""
    with service.store.connection() as lock:
        lock.autocommit = True
        if not lock.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,3)) AS ok", (job_id,)
        ).fetchone()["ok"]:
            return
        try:
            row = service.get(job_id)
            if row["status"] in TERMINAL:
                return
            spec = ScreeningRequest.model_validate(row["spec"])
            steps = row["steps"]
            directory = service.root / "data/coordinator" / job_id
            directory.mkdir(parents=True, exist_ok=True)
            reports = list(row["reports"])
            service.update(job_id, status="running", worker_pid=os.getpid(), error=None)

            def check():
                if service.get(job_id)["cancel_requested"]:
                    raise JobCancelled()

            def begin(index, message):
                check()
                for i in range(index):
                    steps[i]["status"] = "complete"
                steps[index]["status"] = "running"
                service.update(job_id, steps=steps, message=message)

            client = None
            if spec.langfuse and service.catalog()["tracing_available"]:
                from langfuse import Langfuse

                from clinical_trial_patient_matching.review_observability import (
                    redact_export,
                    redact_payload,
                )

                client = Langfuse(
                    mask=redact_payload, mask_otel_spans=redact_export, timeout=15
                )
                trace_id = client.create_trace_id(seed=job_id)
                service.update(
                    job_id, trace_url=client.get_trace_url(trace_id=trace_id)
                )
            from contextlib import nullcontext

            from langchain_core.runnables.config import var_child_runnable_config
            from langfuse import propagate_attributes
            from langfuse.langchain import CallbackHandler

            handler = (
                CallbackHandler(trace_context={"trace_id": trace_id})
                if client
                else None
            )
            context = (
                client.start_as_current_observation(
                    name="coordinator-screening", trace_context={"trace_id": trace_id}
                )
                if client
                else nullcontext()
            )
            token = var_child_runnable_config.set(
                {"callbacks": [handler] if handler else []}
            )
            try:
                with propagate_attributes(session_id=job_id), context:
                    begin(0, "Loading and freezing the selected trial")
                    trial = service.load_trial(spec)
                    (directory / "trial.json").write_text(
                        trial.model_dump_json(indent=2)
                    )
                    begin(1, "Checking the prepared Synthea patient database")
                    if not service.catalog()["databases"][0]["available"]:
                        raise ValueError("Synthea patient database is unavailable")
                    begin(
                        2, "Loading local models, retrieving candidates, and reranking"
                    )
                    selected = retriever(service, spec, trial, directory)
                    if not selected:
                        raise ValueError("No patients were retrieved")
                    total = len(selected) * len(trial.criteria)
                    service.update(job_id, total=total)
                    begin(3, f"Assessing {len(selected)} shortlisted patients")
                    interpreter = (
                        anthropic_interpreter(os.environ["ANTHROPIC_MODEL"])
                        if spec.live_llm
                        else None
                    )
                    finished_ids = {r["patient_id"] for r in reports}
                    for rank, (patient_id, cutoff) in enumerate(selected, 1):
                        if patient_id in finished_ids:
                            continue
                        profile = Profile.model_validate_json(
                            (
                                service.root
                                / "data/class5/profiles"
                                / f"{patient_id}.json"
                            ).read_text()
                        )
                        results = []
                        for criterion in trial.criteria:
                            check()
                            service.update(
                                job_id,
                                message=(
                                    f"Patient {rank}/{len(selected)} · "
                                    f"{criterion.criterion_id}"
                                ),
                            )
                            results.append(
                                assess(
                                    profile,
                                    trial,
                                    criterion,
                                    cutoff,
                                    "calendar",
                                    interpreter,
                                )
                            )
                            service.update(
                                job_id,
                                processed=(rank - 1) * len(trial.criteria)
                                + len(results),
                            )
                        overall, conflicts, findings = aggregate(
                            trial, profile, results
                        )
                        report = ScreeningReport(
                            trial_id=trial.trial_id,
                            trial_version=trial.trial_version,
                            trial_source_reference=trial.source_reference,
                            patient_id=patient_id,
                            variant=profile.variant,
                            profile_version=profile.profile_version,
                            assessment_time=cutoff,
                            time_basis="calendar",
                            report_key=digest(
                                [job_id, patient_id, profile.profile_version]
                            ),
                            configuration={
                                "engine": "coordinator-v1",
                                "live_llm": spec.live_llm,
                                "age_policy": "chronological-age-v1",
                            },
                            results=results,
                            required_criterion_ids=[
                                c.criterion_id for c in trial.criteria
                            ],
                            overall=overall,
                            conflicts=conflicts,
                            findings=findings,
                            follow_up=[r.follow_up for r in results if r.follow_up],
                        )
                        check()
                        payload = report.model_dump(mode="json")
                        payload["rank"] = rank
                        for result in payload["results"]:
                            result["screening_outcome"] = screening_outcome(result)
                        reports.append(payload)
                        service.update(job_id, reports=reports)
                        (directory / f"report-{rank}.json").write_text(
                            json.dumps(payload, indent=2)
                        )
                    begin(4, "Preparing the results table and CSV download")
                    check()
                    for step in steps:
                        step["status"] = "complete"
                    # Lock the row to serialize cancellation with final publication.
                    with service.store.connection() as conn:
                        cancelled = conn.execute(
                            "SELECT cancel_requested FROM screening.coordinator_jobs "
                            "WHERE job_id=%s FOR UPDATE",
                            (job_id,),
                        ).fetchone()
                        if cancelled["cancel_requested"]:
                            raise JobCancelled()
                        conn.execute(
                            "UPDATE screening.coordinator_jobs "
                            "SET status='completed',steps=%s,"
                            "message='Screening finished; "
                            "reports require coordinator review',"
                            "updated_at=now() WHERE job_id=%s",
                            (Jsonb(steps), job_id),
                        )
            finally:
                var_child_runnable_config.reset(token)
                if client:
                    client.flush()
        except JobCancelled:
            steps = service.get(job_id)["steps"]
            for step in steps:
                if step["status"] == "running":
                    step["status"] = "cancelled"
            service.update(
                job_id,
                status="cancelled",
                steps=steps,
                message="Cancelled; completed patient reports preserved",
            )
        except Exception as error:
            # Never return narratives, credentials, or provider requests in errors.
            steps = service.get(job_id)["steps"]
            for step in steps:
                if step["status"] == "running":
                    step["status"] = "failed"
            service.update(
                job_id,
                status="failed",
                steps=steps,
                error=type(error).__name__,
                message=(
                    "Screening stopped. Completed reports were preserved; "
                    "see the local worker log."
                ),
            )
            raise
        finally:
            lock.execute("SELECT pg_advisory_unlock(hashtextextended(%s,3))", (job_id,))


def export_csv(row):
    if row["status"] not in TERMINAL:
        raise ReviewConflict("Wait until the run finishes before exporting")
    columns = [
        "job_id",
        "run_status",
        "trial_id",
        "patient_id",
        "rank",
        "assessment_time",
        "overall",
        "evidence_score",
        "criterion_id",
        "criterion_type",
        "predicate",
        "screening_outcome",
        "clinical_status",
        "verified",
        "processing_status",
        "evidence_state",
        "reason",
        "follow_up",
        "evidence_ids",
        "source_references",
    ]
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    for report in row["reports"]:
        for result in report["results"]:
            values = {
                "job_id": row["job_id"],
                "run_status": row["status"],
                **{
                    k: report[k]
                    for k in (
                        "trial_id",
                        "patient_id",
                        "rank",
                        "assessment_time",
                        "overall",
                    )
                },
                "evidence_score": report["eligibility_score"]["value"],
                **{
                    k: result.get(k)
                    for k in (
                        "criterion_id",
                        "criterion_type",
                        "predicate",
                        "verified",
                        "processing_status",
                        "evidence_state",
                        "reason",
                        "follow_up",
                    )
                },
                "screening_outcome": screening_outcome(result),
                "clinical_status": result["status"],
                "evidence_ids": json.dumps(result["evidence_ids"]),
                "source_references": json.dumps(result["source_references"]),
            }
            # Prevent spreadsheet formula execution from record text or model output.
            writer.writerow(
                {
                    k: "'" + v
                    if isinstance(v, str)
                    and v.lstrip().startswith(("=", "+", "-", "@"))
                    else v
                    for k, v in values.items()
                }
            )
    return "\ufeff" + output.getvalue()


def main():
    load_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", required=True)
    args = parser.parse_args()
    service = CoordinatorStore(ReviewStore())
    service.setup()
    run_job(service, args.worker)


if __name__ == "__main__":
    main()
