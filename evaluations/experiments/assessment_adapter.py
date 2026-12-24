"""Transport public numbered notes to the coordinator's actual assessment engine.

This evaluates narrative criterion assessment, not Synthea extraction/retrieval.
No expert labels or released model predictions are accepted by the adapter.
"""

import hashlib
import time
from pathlib import Path

from langchain_core.runnables.config import var_child_runnable_config

import clinical_trial_patient_matching.assessment.engine as assessment
from clinical_trial_patient_matching.application.screening import screen_patient
from clinical_trial_patient_matching.domain.identity import digest
from clinical_trial_patient_matching.patients.profiles import (
    Claim,
    Record,
    build_profile,
    linked_fact,
)
from evaluations.datasets.criterion_annotations import (
    INPUT_FIELDS,
    map_label,
    sentence_ids,
    sentences,
    validate_input,
)

VERSION = "coordinator-assessment-eval-v1"


def adapt_case(case):
    """Wrap literal source sentences, without inventing extracted medical facts."""
    validate_input(case)
    original = sentences(case["note"])
    record = Record(
        patient_id=case["patient_id"],
        dataset="ncbi/TrialGPT-Criterion-Annotations",
        record_id=digest([case["patient_id"], case["note"]]),
        version=digest(case["note"]),
        text=case["note"],
    )
    facts, ids = [], {}
    for identifier, text in original.items():
        fact = linked_fact(
            record,
            Claim(
                concept=f"verbatim sentence {identifier} (not a medical assertion)",
                value=text,
                assertion="affirmed",
                experiencer="patient",
                time_context="described presentation; no calendar date supplied",
                quote=text,
            ),
            {"text": case["note"], "sentence_id": identifier},
        )
        facts.append(fact)
        ids[fact.fact_id] = identifier
    profile = build_profile(
        [], None, {"adapter": VERSION, "semantic_extraction": False}, facts
    )
    criterion = assessment.Criterion(
        criterion_id=f"annotation-{case['annotation_id']}",
        criterion_type=case["criterion_type"],
        predicate=case["criterion_text"],
    )
    trial = assessment.Trial(
        trial_id=case["trial_id"],
        trial_version=digest([case["trial_id"], case["criterion_text"]]),
        source_reference="frozen TrialGPT criterion; no invented rule mapping",
        criteria=[criterion],
    )
    return profile, trial, criterion, ids


def run_coordinator_case(
    case, model_name=None, config=None, interpreter=None, prompt=None
):
    if set(case) != set(INPUT_FIELDS):
        raise ValueError("Unapproved matcher input fields")
    started = time.monotonic()
    calls = []
    result = None

    def audit(event):
        calls[-1].update(event["raw"].get("usage_metadata") or {})

    try:
        profile, trial, criterion, ids = adapt_case(case)
        base = interpreter or assessment.anthropic_interpreter(
            model_name, audit=audit, prompt=prompt
        )

        def invoke(context, feedback):
            calls.append({})
            return base(context, feedback)

        token = var_child_runnable_config.set(config or {})
        try:
            report = screen_patient(
                profile,
                trial,
                None,
                "described_presentation",
                invoke,
                configuration={
                    "engine": VERSION,
                    "model": model_name,
                    "prompt_sha256": digest(prompt) if prompt else None,
                },
            )
            result = report.results[0]
        finally:
            var_child_runnable_config.reset(token)
        cited = sorted({ids[c.fact_id] for c in result.citations})
        pred = {
            "status": result.status,
            "sentences": cited,
            "reason": result.reason,
            "processing_status": result.processing_status,
            "error_type": "AssessmentFailure"
            if result.processing_status != "complete"
            else None,
            "citations_exist": True,
            "engine_result": result.model_dump(mode="json"),
            "verified": result.verified,
        }
    except Exception as error:
        pred = {
            "status": "unknown",
            "sentences": [],
            "reason": "Processing failed",
            "processing_status": "failed",
            "error_type": type(error).__name__,
            "citations_exist": False,
            "verified": False,
        }
    return {
        **pred,
        "patient_id": case["patient_id"],
        "annotation_id": case["annotation_id"],
        "latency_seconds": time.monotonic() - started,
        "model_attempts": len(calls),
        "tool_attempts": 0,
        "input_tokens": sum(c.get("input_tokens", 0) for c in calls),
        "output_tokens": sum(c.get("output_tokens", 0) for c in calls),
        "calls_without_usage": sum(not c for c in calls),
        "cost_usd": None,
    }


def released_trialgpt(selected, gold, source_manifest, source_root):
    """Load comparison outputs only after inference, from hash-verified release."""
    import duckdb

    source = source_manifest["source"]
    released = {}
    for filename in source["files"]:
        path = Path(source_root) / Path(filename).name
        if hashlib.sha256(path.read_bytes()).hexdigest() != source["sha256"][filename]:
            raise ValueError("Released baseline source hash mismatch")
        with duckdb.connect() as conn:
            cursor = conn.execute("SELECT * FROM read_parquet(?)", [str(path)])
            columns = [c[0] for c in cursor.description]
            for values in cursor.fetchall():
                row = dict(zip(columns, values, strict=True))
                released[row["annotation_id"]] = row
    output = []
    for case in selected:
        row = released[case["annotation_id"]]
        if {k: row[k] for k in INPUT_FIELDS} != case:
            raise ValueError("Released baseline input identity/content mismatch")
        try:
            status = map_label(case["criterion_type"], row["gpt4_eligibility"])
            refs = sentence_ids(row["gpt4_sentences"])
            complete, error = "complete", None
        except (ValueError, TypeError):
            status, refs, complete, error = "unknown", [], "failed", "InvalidRelease"
        output.append(
            {
                "input": case,
                "expected": gold[case["annotation_id"]],
                "prediction": {
                    "patient_id": case["patient_id"],
                    "annotation_id": case["annotation_id"],
                    "status": status,
                    "sentences": refs,
                    "reason": row["gpt4_explanation"] or "Released prediction",
                    "processing_status": complete,
                    "error_type": error,
                    "citations_exist": set(refs) <= sentences(case["note"]).keys(),
                    "latency_seconds": 0,
                    "latency_unavailable": True,
                    "usage_unavailable": True,
                    "origin": "released_TrialGPT_GPT4_prediction_not_a_new_run",
                },
            }
        )
    return output
