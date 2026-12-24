"""Frozen synthetic baseline for the shared application service."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from clinical_trial_patient_matching.application.screening import (
    AssessmentContext,
    screen_patient,
)
from clinical_trial_patient_matching.assessment.engine import Criterion, Trial
from clinical_trial_patient_matching.assessment.policy import screening_outcome
from clinical_trial_patient_matching.domain.criteria import Rule
from clinical_trial_patient_matching.patients.profiles import (
    Claim,
    Profile,
    Record,
    build_profile,
    linked_fact,
)

BASELINE = json.loads(
    (Path(__file__).parents[1] / "fixtures/screening/baseline.json").read_text()
)
CUTOFF = datetime.fromisoformat(BASELINE["assessment_time"])


def inputs(case):
    facts = []
    if case["value"] is not None:
        when = CUTOFF + timedelta(days=case.get("days_after_cutoff", 0))
        text = f"Synthetic HbA1c: {case['value']} %"
        record = Record(
            patient_id=case["id"],
            dataset="synthetic",
            record_id=case["id"],
            text=text,
            available_time=when,
        )
        facts.append(
            linked_fact(
                record,
                Claim(
                    concept="HbA1c",
                    value=case["value"],
                    unit="%",
                    assertion="affirmed",
                    experiencer="patient",
                    clinical_time=when,
                    time_context="current presentation",
                    quote=text,
                ),
                {"text": text},
            )
        )
    # An empty profile still needs a patient identity, without fabricated facts.
    profile = (
        build_profile([], None, {"provider": "synthetic"}, facts)
        if facts
        else Profile(
            patient_id=case["id"],
            variant="synthetic",
            profile_version="empty-v1",
            configuration={"provider": "synthetic"},
            facts=[],
            conflicts=[],
            findings=[],
            attempts=[],
            status="validated",
        )
    )
    rule = Rule(
        kind="threshold",
        concept="HbA1c",
        operator="lt",
        value=BASELINE["threshold"],
        unit="%",
        source_bullet_id="c1",
        criterion_type=case["kind"],
        source_quote="HbA1c <8.5%",
    )
    trial = Trial(
        trial_id="synthetic-trial",
        trial_version="frozen-v1",
        source_reference="synthetic-screening-v1",
        criteria=[
            Criterion(
                criterion_id="c1",
                criterion_type=case["kind"],
                predicate=rule.source_quote,
                rule=rule,
                reviewed_mapping=True,
            )
        ],
    )
    return profile, trial


@pytest.mark.parametrize("case", BASELINE["cases"], ids=lambda c: c["id"])
def test_frozen_screening_baseline(case):
    profile, trial = inputs(case)
    report = screen_patient(profile, trial, CUTOFF)
    assert screening_outcome(report.results[0].model_dump()) == case["outcome"]
    assert report.overall == case["overall"]
    assert report.human_review_required
    assert screen_patient(profile, trial, CUTOFF) == report


def test_time_scope_is_explicit():
    with pytest.raises(ValidationError):
        AssessmentContext()
    with pytest.raises(ValidationError):
        AssessmentContext(assessment_time=CUTOFF.replace(tzinfo=None))
    with pytest.raises(ValidationError):
        AssessmentContext(assessment_time=CUTOFF, time_basis="described_presentation")
    assert (
        AssessmentContext(time_basis="described_presentation").assessment_time is None
    )


def test_manifest_changes_when_scope_or_configuration_changes():
    profile, trial = inputs(BASELINE["cases"][0])
    first = screen_patient(profile, trial, CUTOFF)
    later = screen_patient(profile, trial, CUTOFF + timedelta(days=1))
    configured = screen_patient(profile, trial, CUTOFF, configuration={"model": "test"})
    assert len({first.report_key, later.report_key, configured.report_key}) == 3
    assert "screening_manifest" in first.configuration


def test_cancellation_stops_before_interpretation_and_partial_publication():
    profile, trial = inputs(BASELINE["cases"][0])
    published = []

    def cancel(criterion):
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        screen_patient(
            profile,
            trial,
            CUTOFF,
            before_criterion=cancel,
            after_criterion=lambda *args: published.append(args),
        )
    assert published == []


def test_failed_evidence_is_transformed_before_aggregation():
    profile, trial = inputs(BASELINE["cases"][0])

    def failed(criterion, result):
        return result.model_copy(
            update={
                "status": "unknown",
                "verified": False,
                "processing_status": "failed",
                "follow_up": "Retry failed lookup",
            }
        )

    report = screen_patient(profile, trial, CUTOFF, transform_result=failed)
    assert report.overall == "needs_review"
    assert report.eligibility_score.unresolved == 1


@pytest.mark.parametrize("kind", ["inclusion", "exclusion"])
def test_narrative_evaluator_and_application_agree_with_recorded_response(kind):
    from evaluations.experiments.assessment_adapter import (
        adapt_case,
        run_coordinator_case,
    )

    case = {
        "annotation_id": 1,
        "patient_id": "synthetic-narrative",
        "note": "0. Active infection is documented.",
        "trial_id": "NCT00000001",
        "criterion_type": kind,
        "criterion_text": "Active infection",
    }
    profile, trial, _, _ = adapt_case(case)

    def recorded(context, feedback):
        fact = context["facts"][0]
        return {
            "status": "met",
            "predicate_truth": "true",
            "evidence_state": "supported",
            "citations": [{"fact_id": fact["fact_id"], "quote": fact["quote"]}],
            "reason": "Explicit infection in synthetic source.",
        }

    report = screen_patient(profile, trial, None, "described_presentation", recorded)
    evaluated = run_coordinator_case(case, interpreter=recorded)
    assert evaluated["engine_result"] == report.results[0].model_dump(mode="json")
    assert report.overall == "needs_review"  # Narrative remains unverified.
    assert screening_outcome(evaluated["engine_result"]) == (
        "pass" if kind == "inclusion" else "fail"
    )
