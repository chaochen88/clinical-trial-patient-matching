"""Recorded deterministic extraction responses used only in regression tests."""

from clinical_trial_patient_matching.domain.criteria import Extraction, Rule
from clinical_trial_patient_matching.patients.profiles import Claim, NarrativeExtraction


def offline_extract(bullet: dict, feedback=None) -> dict:
    """Reviewed examples only; all other requirements remain visible for review."""
    text = bullet["text"]
    common = {k: bullet[k] for k in ("source_bullet_id", "criterion_type")}
    common["source_quote"] = text
    if text == "Participants must have HbA1c values of 5.6% to 9.5%, inclusive":
        rule = Rule(
            **common,
            kind="range",
            concept="HbA1c",
            lower=5.6,
            upper=9.5,
            lower_inclusive=True,
            upper_inclusive=True,
            unit="%",
        )
    elif text == (
        "Have any episodes of severe hypoglycemia and/or hypoglycemia "
        "unawareness within the 6 months prior to screening"
    ):
        children = [
            Rule(**common, kind="condition", concept=concept, window={"months": 6})
            for concept in ("severe hypoglycemia episode", "hypoglycemia unawareness")
        ]
        rule = Rule(
            **common,
            kind="group",
            concept="hypoglycemia",
            logic="any",
            children=children,
        )
        return Extraction(
            rules=[rule],
            review_findings=[
                "Time-window boundary wording requires reviewer confirmation."
            ],
        ).model_dump()
    elif text == (
        "Participants must have been using multiple daily injections "
        "without interruption for at least 3 months"
    ):
        rule = Rule(
            **common,
            kind="duration",
            concept="multiple daily injections",
            operator="ge",
            value=3,
            unit="calendar_months",
            uninterrupted=True,
        )
    else:
        return {
            "rules": [],
            "review_findings": [
                "Offline demo has no reviewed extraction for this bullet."
            ],
        }
    return Extraction(rules=[rule], review_findings=[]).model_dump()


def offline_patient_extractor(text, feedback):
    """Small auditable example vocabulary, not a general narrative extractor."""
    examples = [
        ("HbA1c", "A1c: 11.3%", 11.3, "%", "affirmed", "current presentation"),
        (
            "HbA1c",
            "HbA1c for this screening encounter is 8.2%.",
            8.2,
            "%",
            "affirmed",
            "current presentation",
        ),
        (
            "diabetic ketoacidosis",
            "concern for possible diabetic ketoacidosis",
            None,
            None,
            "possible",
            "current presentation",
        ),
        (
            "insulin interruption",
            "after not taking his insulin for 3 days",
            3,
            "days",
            "affirmed",
            "three days preceding presentation",
        ),
        (
            "multiple daily injections",
            "Most recently, he has been using insulin glargine 55 units once daily, "
            "and insulin aspart sliding scale 3 times daily.",
            None,
            None,
            "affirmed",
            "most recent regimen",
        ),
    ]
    facts = [
        Claim(
            concept=concept,
            quote=quote,
            value=value,
            unit=unit,
            assertion=assertion,
            experiencer="patient",
            time_context=context,
        )
        for concept, quote, value, unit, assertion, context in examples
        if quote in text
    ]
    return NarrativeExtraction(
        facts=facts,
        findings=[
            "Offline examples cover selected claims only; "
            "other narrative content is unextracted"
        ],
    ).model_dump(mode="json")
