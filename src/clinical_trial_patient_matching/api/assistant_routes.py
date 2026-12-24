"""Patient-scoped, read-only assistant endpoints."""

import os

from fastapi import HTTPException

from clinical_trial_patient_matching.application.patient_assistant import (
    Question,
    ask,
    load_patient,
    patient_catalog,
)
from clinical_trial_patient_matching.infrastructure.access import account, limit_call


def mount_assistant(app, service):
    @app.get("/api/assistant/patients")
    def patients():
        return {
            "patients": patient_catalog(service.data),
            "ai_available": bool(
                os.getenv("ANTHROPIC_API_KEY") and os.getenv("ANTHROPIC_MODEL")
            ),
        }

    @app.post("/api/assistant/patients/{patient_id}/questions")
    def question(patient_id: str, submission: Question):
        try:
            profile = load_patient(service.data, patient_id)
            report = None
            if submission.job_id:
                job = service.get(submission.job_id)
                if (
                    account.get() != "admin"
                    and job.get("owner", "local") != account.get()
                ):
                    raise KeyError(patient_id)
                report = next(
                    (r for r in job["reports"] if r["patient_id"] == patient_id), None
                )
                if report is None:
                    raise KeyError(patient_id)
            if submission.use_ai:
                limit_call(service.store, account.get(), "ai")
            return ask(profile, submission, report)
        except KeyError as error:
            raise HTTPException(
                404, "Patient or patient screening report not found"
            ) from error
        except ValueError as error:
            raise HTTPException(
                422,
                "Unable to produce a validated answer; check patient data "
                "and AI configuration, or try viewing records without AI",
            ) from error
        except Exception as error:
            raise HTTPException(
                503, "Assistant unavailable; try viewing records without AI"
            ) from error
