"""Local coordinator jobs: PostgreSQL trials, Synthea retrieval and screening."""

import argparse
import csv
import io
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, field_validator

from clinical_trial_patient_matching.application.screening import screen_patient
from clinical_trial_patient_matching.assessment.engine import (
    Criterion,
    Trial,
    anthropic_interpreter,
)
from clinical_trial_patient_matching.assessment.policy import screening_outcome
from clinical_trial_patient_matching.domain.base import StrictModel
from clinical_trial_patient_matching.domain.criteria import Rule
from clinical_trial_patient_matching.domain.identity import digest
from clinical_trial_patient_matching.infrastructure.access import account, limit_call
from clinical_trial_patient_matching.infrastructure.environment import load_environment
from clinical_trial_patient_matching.infrastructure.paths import (
    PROJECT_ROOT,
    data_directory,
)
from clinical_trial_patient_matching.infrastructure.review_store import (
    ReviewConflict,
    ReviewStore,
)
from clinical_trial_patient_matching.patients.profiles import Profile
from clinical_trial_patient_matching.trials.extraction import bullets

ENGINE = digest(
    {
        str(p.relative_to(PROJECT_ROOT)): p.read_text()
        for p in (PROJECT_ROOT / "src/clinical_trial_patient_matching").rglob("*.py")
    }
)

STEPS = [
    "Prepare trial information",
    "Prepare Synthea patient information",
    "Search and rerank candidate patients",
    "Assess patient eligibility criteria",
    "Save evidence and prepare reports",
]
STEP_DETAILS = [
    "Load trial requirements and preserve inclusion and exclusion criteria.",
    "Use dated facts extracted from Synthea FHIR during patient import.",
    "Search patient evidence with keywords and embeddings, then rerank candidates.",
    "Apply reviewed rules and optional AI interpretation; retain unresolved evidence.",
    "Save criterion findings, evidence references and review questions for export.",
]
TERMINAL = {"completed", "failed", "cancelled"}


class ScreeningRequest(StrictModel):
    database: str = "synthea"
    trial_source: str = "postgresql"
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


class CoordinatorStore:
    def __init__(self, store, root=None):
        self.store = store
        self.root = Path(root) if root is not None else PROJECT_ROOT
        self.data = self.root / "data" if root is not None else data_directory()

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

            conn.execute("""
                ALTER TABLE screening.coordinator_jobs
                ADD COLUMN IF NOT EXISTS owner text NOT NULL DEFAULT 'local',
                ADD COLUMN IF NOT EXISTS fingerprint text,
                ADD COLUMN IF NOT EXISTS attempts integer NOT NULL DEFAULT 0,
                ADD COLUMN IF NOT EXISTS heartbeat timestamptz
            """)
            conn.execute("""CREATE INDEX IF NOT EXISTS job_lookup
                ON screening.coordinator_jobs(owner,fingerprint,created_at)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS screening.daily_usage(
                username text,kind text,day date DEFAULT CURRENT_DATE,used integer,
                PRIMARY KEY(username,kind,day))""")

    def catalog(self):
        documents = self.data / "patients/documents.jsonl"
        count = 0
        if documents.exists():
            with documents.open(encoding="utf-8") as stream:
                count = sum(bool(line.strip()) for line in stream)
        trials = []
        for path in sorted((self.data / "trials").glob("NCT*-trial.json")):
            trial = Trial.model_validate_json(path.read_text())
            title = trial.trial_id
            source = self.data / "trials/sources" / f"{trial.trial_id}.json"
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
                    "name": "Synthea Ã‚Â· public synthetic patients",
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
            "step_details": STEP_DETAILS,
        }

    def postgres_trials(self, query, trial_id=None):
        if len(query) > 160:
            raise ValueError("Search text is too long")
        with psycopg.connect(
            os.getenv("AACT_DATABASE_URL") or self.store.dsn,
            **({} if os.getenv("AACT_DATABASE_URL") else {"dbname": "aact"}),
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
        path = self.data / "trials" / f"{spec.trial_id}-trial.json"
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

    def fingerprint(self, spec):
        import hashlib

        patients = self.data / "patients"
        inputs = {}
        for name in ("documents.jsonl", "models.json", "manifest.json"):
            path = patients / name
            if path.exists():
                with path.open("rb") as stream:
                    inputs[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        return digest(
            [
                spec.model_dump(),
                self.load_trial(spec).model_dump(mode="json"),
                inputs,
                os.getenv("ANTHROPIC_MODEL") if spec.live_llm else None,
                ENGINE,
            ]
        )

    def create(self, spec):
        return self.submit(spec)[0]

    def submit(self, spec, force=False):
        if spec.live_llm and not self.catalog()["live_available"]:
            raise ValueError("Live LLM credentials/model are not configured")
        if not self.catalog()["databases"][0]["available"]:
            raise ValueError("The prepared Synthea database is missing")
        key = self.fingerprint(spec)
        job_id = str(uuid4())
        with self.store.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(817401)")
            prior = conn.execute(
                """
                SELECT job_id,status FROM screening.coordinator_jobs
                WHERE owner=%s AND fingerprint=%s AND NOT cancel_requested
                AND (status IN ('queued','running') OR
                    (status='completed' AND NOT %s AND jsonb_array_length(reports)>0))
                ORDER BY (status='completed'),created_at DESC LIMIT 1
            """,
                (account.get(), key, force),
            ).fetchone()
            if prior:
                return prior["job_id"], prior["status"], True
            conn.execute(
                "INSERT INTO screening.coordinator_jobs"
                "(owner,fingerprint,job_id,spec,steps) "
                "VALUES (%s,%s,%s,%s,%s)",
                (
                    account.get(),
                    key,
                    job_id,
                    Jsonb(spec.model_dump()),
                    Jsonb(
                        [
                            {
                                "name": name,
                                "status": "pending",
                                "detail": detail,
                                "activities": [],
                            }
                            for name, detail in zip(STEPS, STEP_DETAILS, strict=True)
                        ]
                    ),
                ),
            )
        return job_id, "queued", False

    def get(self, job_id):
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT * FROM screening.coordinator_jobs WHERE job_id=%s", (job_id,)
            ).fetchone()
        if not row:
            raise KeyError(job_id)
        # Saved jobs may contain outcomes from an older display policy.
        for report in row["reports"]:
            for result in report["results"]:
                result["screening_outcome"] = screening_outcome(result)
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

    def record_progress(self, job_id, index, message):
        """Persist bounded stage activity without copying clinical source text."""
        row = self.get(job_id)
        if row["cancel_requested"]:
            raise JobCancelled()
        if row["status"] in TERMINAL:
            return
        steps = row["steps"]
        step = steps[index]
        message = str(message)[:300]
        activities = step.setdefault("activities", [])
        if not activities or activities[-1]["message"] != message:
            activities.append({"message": message, "at": datetime.now(UTC).isoformat()})
        step["activities"] = activities[-8:]
        step["detail"] = message
        self.update(job_id, steps=steps, message=message)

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
                "UPDATE screening.coordinator_jobs SET cancel_requested=true, "
                "status=CASE WHEN status='queued' "
                "THEN 'cancelled' ELSE status END,"
                "message='Cancellation requested; finishing the active operation',"
                "updated_at=now() WHERE job_id=%s",
                (job_id,),
            )


def retrieve_candidates(service, spec, trial, directory):
    from clinical_trial_patient_matching.retrieval.documents import SearchDocument
    from clinical_trial_patient_matching.retrieval.pipeline import (
        ENCODER,
        RERANKER,
        Models,
        TrialQuery,
        run,
    )

    root = service.data
    job_id = directory.name

    def progress(message):
        service.record_progress(job_id, 2, message)

    progress("Loading the prepared Synthea patient search index")
    documents = [
        SearchDocument.model_validate_json(line)
        for line in (root / "patients/documents.jsonl").read_text().splitlines()
        if line.strip()
    ]
    config = json.loads((root / "patients/models.json").read_text())
    progress(f"Loaded {len(documents)} patient search documents")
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
    progress(f"Loading AI retrieval models: {ENCODER} and {RERANKER}")
    models = Models(config["encoder_revision"], config["reranker_revision"])
    result = run(
        documents,
        query,
        models,
        directory / "retrieval",
        root / "patients/embeddings",
        shortlist_k=spec.patient_limit,
        progress=progress,
    )
    selected = [r for r in result["shortlist"] if r["selected"]]
    progress(
        f"Selected {len(selected)} candidates from {len(documents)} patient records"
    )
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
            if (
                row.get("fingerprint")
                and service.fingerprint(spec) != row["fingerprint"]
            ):
                raise ValueError("Inputs changed after submission")
            steps = row["steps"]
            directory = service.data / "runs/coordinator" / job_id
            directory.mkdir(parents=True, exist_ok=True)
            reports = list(row["reports"])
            service.update(job_id, status="running", worker_pid=os.getpid(), error=None)

            def check():
                if service.get(job_id)["cancel_requested"]:
                    raise JobCancelled()

            def begin(index, message):
                nonlocal steps
                check()
                steps = service.get(job_id)["steps"]
                for i in range(index):
                    steps[i]["status"] = "complete"
                steps[index]["status"] = "running"
                service.update(job_id, steps=steps, message=message)
                service.record_progress(job_id, index, message)

            client = None
            if spec.langfuse and service.catalog()["tracing_available"]:
                from langfuse import Langfuse

                from clinical_trial_patient_matching.infrastructure import observability

                client = Langfuse(
                    mask=observability.redact_payload,
                    mask_otel_spans=observability.redact_export,
                    timeout=15,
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
                    inclusions = sum(
                        c.criterion_type == "inclusion" for c in trial.criteria
                    )
                    reviewed = sum(
                        bool(c.rule and c.reviewed_mapping) for c in trial.criteria
                    )
                    source = (
                        "AACT registry text"
                        if spec.trial_source == "postgresql"
                        else "reviewed trial snapshot"
                    )
                    service.record_progress(
                        job_id,
                        0,
                        f"{source}: {inclusions} inclusion and "
                        f"{len(trial.criteria) - inclusions} exclusion criteria; "
                        f"{reviewed} reviewed rule mappings",
                    )
                    service.record_progress(
                        job_id,
                        0,
                        "Trial requirements are prepared from saved source text. "
                        "AI interpretation is applied during assessment when enabled.",
                    )
                    (directory / "trial.json").write_text(
                        trial.model_dump_json(indent=2)
                    )
                    begin(1, "Checking the prepared Synthea patient database")
                    collection = service.catalog()["databases"][0]
                    if not collection["available"]:
                        raise ValueError("Synthea patient database is unavailable")
                    service.record_progress(
                        job_id,
                        1,
                        f"{collection['patients']} Synthea profiles available; "
                        "FHIR information extraction was completed during import",
                    )
                    service.record_progress(
                        job_id,
                        1,
                        "Using normalized diagnoses, medications, measurements, "
                        "dates and source references from the prepared FHIR collection",
                    )
                    begin(
                        2, "Loading local models, retrieving candidates, and reranking"
                    )
                    selected = retriever(service, spec, trial, directory)
                    if not selected:
                        raise ValueError("No patients were retrieved")
                    total = len(selected) * len(trial.criteria)
                    service.update(job_id, total=total)
                    begin(3, f"Assessing {len(selected)} shortlisted patients")
                    base_interpreter = (
                        anthropic_interpreter(os.environ["ANTHROPIC_MODEL"])
                        if spec.live_llm
                        else None
                    )
                    interpreter = None
                    if base_interpreter:
                        model_name = os.environ["ANTHROPIC_MODEL"]
                        service.record_progress(
                            job_id,
                            3,
                            "Assessment engine: reviewed Python rules + "
                            f"AI model {model_name}",
                        )

                        def interpreter(context, feedback):
                            action = (
                                "repairing structured output"
                                if feedback
                                else "interpreting patient evidence"
                            )
                            service.record_progress(
                                job_id, 3, f"AI model {model_name}: {action}"
                            )
                            limit_call(service.store, row["owner"], "ai")
                            return base_interpreter(context, feedback)
                    else:
                        service.record_progress(
                            job_id,
                            3,
                            "Assessment engine: reviewed Python rules; "
                            "unsupported requirements remain unresolved",
                        )
                    finished_ids = {r["patient_id"] for r in reports}
                    for rank, (patient_id, cutoff) in enumerate(selected, 1):
                        if patient_id in finished_ids:
                            continue
                        profile = Profile.model_validate_json(
                            (
                                service.data
                                / "patients/profiles"
                                / f"{patient_id}.json"
                            ).read_text()
                        )
                        service.record_progress(
                            job_id,
                            3,
                            f"Patient {rank}/{len(selected)}: "
                            f"loaded {len(profile.facts)} dated evidence facts; "
                            f"screening cutoff {cutoff.isoformat()}",
                        )
                        completed = 0

                        def before(criterion, rank=rank):
                            check()
                            service.record_progress(
                                job_id,
                                3,
                                (
                                    f"Patient {rank}/{len(selected)} - "
                                    f"checking {criterion.criterion_type} criterion "
                                    f"{criterion.criterion_id}"
                                ),
                            )

                        def after(criterion, result, rank=rank):
                            nonlocal completed
                            completed += 1
                            service.update(
                                job_id,
                                processed=(rank - 1) * len(trial.criteria) + completed,
                            )
                            service.record_progress(
                                job_id,
                                3,
                                f"Patient {rank}/{len(selected)}: criterion "
                                f"{completed}/{len(trial.criteria)} complete "
                                f"via {result.method.replace('_', ' ')}",
                            )

                        report = screen_patient(
                            profile,
                            trial,
                            cutoff,
                            "calendar",
                            interpreter,
                            report_key=digest(
                                [job_id, patient_id, profile.profile_version]
                            ),
                            configuration={
                                "engine": "coordinator-v1",
                                "live_llm": spec.live_llm,
                                "model": os.environ.get("ANTHROPIC_MODEL")
                                if spec.live_llm
                                else "deterministic",
                                "age_policy": "chronological-age-v1",
                            },
                            before_criterion=before,
                            after_criterion=after,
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
                    service.record_progress(
                        job_id,
                        4,
                        f"Saved {len(reports)} patient reports with criterion evidence "
                        "and unresolved questions; CSV export is ready",
                    )
                    check()
                    steps = service.get(job_id)["steps"]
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
