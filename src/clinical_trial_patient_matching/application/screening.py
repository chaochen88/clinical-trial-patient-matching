"""One patient-screening path; IO and job lifecycle stay in the callers."""

from contextlib import nullcontext
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, model_validator

import clinical_trial_patient_matching.assessment.engine as assessment
from clinical_trial_patient_matching.assessment.policy import POLICY_VERSION
from clinical_trial_patient_matching.domain.base import StrictModel
from clinical_trial_patient_matching.domain.identity import digest
from clinical_trial_patient_matching.patients.profiles import Profile

SERVICE_VERSION = "patient-screening-v1"


class AssessmentContext(StrictModel):
    assessment_time: AwareDatetime | None = None
    time_basis: Literal["calendar", "described_presentation"] = "calendar"

    @model_validator(mode="after")
    def explicit_time(self):
        if self.time_basis != "described_presentation" and self.assessment_time is None:
            raise ValueError("Dated screening requires an assessment time")
        if self.time_basis == "described_presentation" and self.assessment_time:
            raise ValueError("Described presentation must not invent a calendar date")
        return self


def screen_patient(
    profile: Profile,
    trial: assessment.Trial,
    assessment_time: datetime | None,
    time_basis="calendar",
    interpreter=None,
    *,
    report_key=None,
    configuration=None,
    before_criterion=None,
    after_criterion=None,
    transform_result=None,
    criterion_context=None,
):
    """Assess, validate and aggregate one frozen patient/trial pair.

    Hooks provide cancellation/progress, review evidence-failure handling and
    telemetry without putting database or transport dependencies in this service.
    A transformation runs before source validation and aggregation.
    """
    context = AssessmentContext(assessment_time=assessment_time, time_basis=time_basis)
    if len({f.fact_id for f in profile.facts}) != len(profile.facts):
        raise ValueError("Duplicate evidence IDs")
    if len({c.criterion_id for c in trial.criteria}) != len(trial.criteria):
        raise ValueError("Duplicate criterion IDs")
    config = dict(configuration or {})
    manifest = {
        "service_version": SERVICE_VERSION,
        "policy_version": POLICY_VERSION,
        "assessment_version": assessment.VERSION,
        "default_prompt_sha256": digest(assessment.PROMPT),
        "interpretation_schema_sha256": digest(
            assessment.NarrativeInterpretation.model_json_schema()
        ),
        "trial_sha256": digest(trial.model_dump(mode="json")),
        "profile_sha256": digest(profile.model_dump(mode="json")),
        **context.model_dump(mode="json"),
        "configuration_sha256": digest(config),
    }
    config["screening_manifest"] = manifest
    results = []
    for criterion in trial.criteria:
        if before_criterion:
            before_criterion(criterion)
        scope = criterion_context(criterion) if criterion_context else nullcontext()
        with scope:
            result = assessment.assess(
                profile,
                trial,
                criterion,
                context.assessment_time,
                context.time_basis,
                interpreter,
            )
        if transform_result:
            result = transform_result(criterion, result)
        assessment.validate_citations(result, profile, profile.facts)
        results.append(result)
        if after_criterion:
            after_criterion(criterion, result)
    overall, conflicts, findings = assessment.aggregate(trial, profile, results)
    return assessment.ScreeningReport(
        trial_id=trial.trial_id,
        trial_version=trial.trial_version,
        trial_source_reference=trial.source_reference,
        patient_id=profile.patient_id,
        variant=profile.variant,
        profile_version=profile.profile_version,
        assessment_time=context.assessment_time,
        time_basis=context.time_basis,
        report_key=report_key or digest(manifest),
        configuration=config,
        results=results,
        required_criterion_ids=[c.criterion_id for c in trial.criteria],
        overall=overall,
        conflicts=conflicts,
        findings=findings,
        follow_up=[r.follow_up for r in results if r.follow_up],
    )
