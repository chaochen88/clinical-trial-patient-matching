"""Same-origin local routes for the coordinator workspace."""

import os
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from clinical_trial_patient_matching.infrastructure.access import account, limit_call
from clinical_trial_patient_matching.infrastructure.review_store import ReviewConflict
from clinical_trial_patient_matching.workers.screening_jobs import (
    TERMINAL,
    CoordinatorStore,
    ScreeningRequest,
    export_csv,
)


def mount_coordinator(app, store):
    service = CoordinatorStore(store)
    from clinical_trial_patient_matching.api.assistant_routes import mount_assistant

    mount_assistant(app, service)

    def owned(job_id):
        row = service.get(job_id)
        if account.get() != "admin" and row["owner"] != account.get():
            raise KeyError(job_id)
        return row

    @app.get("/", include_in_schema=False)
    @app.get("/coordinator", include_in_schema=False)
    def workspace():
        return FileResponse(Path(__file__).with_name("static") / "coordinator.html")

    @app.get("/api/coordinator/catalog")
    def catalog():
        return {
            **service.catalog(),
            "sessions": os.getenv("SCREENING_ENV") == "production",
            "environment": os.getenv("SCREENING_ENV", "local"),
        }

    @app.get("/api/coordinator/trials")
    def trials(q: str = ""):
        try:
            return service.postgres_trials(q.strip())
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except Exception as error:
            raise HTTPException(503, "PostgreSQL/AACT is unavailable") from error

    @app.get("/api/coordinator/jobs")
    def recent_jobs():
        with store.connection() as conn:
            return conn.execute(
                "SELECT job_id,spec,status,message,created_at "
                "FROM screening.coordinator_jobs WHERE (owner=%s OR %s) "
                "ORDER BY created_at DESC LIMIT 20",
                (account.get(), account.get() == "admin"),
            ).fetchall()

    @app.post("/api/coordinator/jobs", status_code=202)
    def start_job(submission: ScreeningRequest, force: bool = False):
        try:
            limit_call(store, account.get(), "jobs")
            job_id, status, reused = service.submit(submission, force)
            return {"job_id": job_id, "status": status, "reused": reused}
        except ReviewConflict as error:
            raise HTTPException(409, str(error)) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except Exception as error:
            raise HTTPException(
                503, "Unable to start screening; check the local databases"
            ) from error

    @app.get("/api/coordinator/jobs/{job_id}")
    def job_status(job_id: str):
        try:
            row = owned(job_id)
            if row["status"] == "queued":
                with store.connection() as conn:
                    pos = conn.execute(
                        """SELECT count(*) AS n FROM screening.coordinator_jobs
                    WHERE status IN ('running','queued') AND created_at<=%s""",
                        (row["created_at"],),
                    ).fetchone()["n"]
                    row["message"] = f"Queue position {pos}"
            row["reports_count"] = len(row["reports"])
            if row["status"] not in TERMINAL:
                row["reports"] = []
            return row
        except KeyError as error:
            raise HTTPException(404, "Screening run not found") from error

    @app.post("/api/coordinator/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        try:
            owned(job_id)
            service.cancel(job_id)
            return {"cancel_requested": True}
        except KeyError as error:
            raise HTTPException(404, "Screening run not found") from error
        except ReviewConflict as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/api/coordinator/jobs/{job_id}/results.csv")
    def csv_download(job_id: str):
        try:
            row = owned(job_id)
            body = export_csv(row)
            return Response(
                body,
                media_type="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": (
                        f'attachment; filename="screening-'
                        f'{row["spec"]["trial_id"]}-{job_id[:8]}.csv"'
                    ),
                    "Cache-Control": "no-store",
                },
            )
        except KeyError as error:
            raise HTTPException(404, "Screening run not found") from error
        except ReviewConflict as error:
            raise HTTPException(409, str(error)) from error

    return service
