"""Synthea import and frozen trial import publish usable application inputs."""

import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from clinical_trial_patient_matching.assessment.engine import Trial
from clinical_trial_patient_matching.patients.ingestion import import_patients
from clinical_trial_patient_matching.patients.profiles import Profile
from clinical_trial_patient_matching.retrieval.documents import SearchDocument
from clinical_trial_patient_matching.trials.importer import import_trial

FHIR = Path(__file__).parents[1] / "fixtures/patient_profiles/synthea-hba1c.json"
CUTOFF = datetime(2021, 1, 13, 23, 59, tzinfo=UTC)
REVISIONS = {"encoder_revision": "a" * 40, "reranker_revision": "b" * 40}


def test_synthea_zip_import_produces_profiles_documents_and_configuration(tmp_path):
    source = tmp_path / "synthea.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("fhir/patient.json", FHIR.read_bytes())
    output = tmp_path / "patients"
    manifest = import_patients(source, output, CUTOFF, **REVISIONS)
    documents = [
        SearchDocument.model_validate_json(line)
        for line in (output / "documents.jsonl").read_text().splitlines()
    ]
    assert manifest["patients"] == len(documents) == 1
    profile = Profile.model_validate_json(
        (output / "profiles" / f"{documents[0].patient_id}.json").read_text()
    )
    assert profile.patient_id == documents[0].patient_id
    assert documents[0].assessment_time == CUTOFF
    assert json.loads((output / "models.json").read_text()) == REVISIONS
    assert not (tmp_path / "fhir").exists()


def test_import_refuses_to_overwrite_existing_evidence(tmp_path):
    output = tmp_path / "patients"
    output.mkdir()
    (output / "existing.json").write_text("preserve this evidence")
    with pytest.raises(ValueError, match="already contains data"):
        import_patients(FHIR, output, CUTOFF, **REVISIONS)
    assert (output / "existing.json").read_text() == "preserve this evidence"


def test_invalid_or_duplicate_input_never_publishes_a_partial_collection(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    (source / "one.json").write_bytes(FHIR.read_bytes())
    (source / "two.json").write_bytes(FHIR.read_bytes())
    output = tmp_path / "patients"
    with pytest.raises(ValueError, match="Duplicate patient"):
        import_patients(source, output, CUTOFF, **REVISIONS)
    assert not output.exists()


def test_import_requires_explicit_cutoff_and_immutable_model_versions(tmp_path):
    with pytest.raises(ValueError, match="timezone"):
        import_patients(
            FHIR, tmp_path / "patients", CUTOFF.replace(tzinfo=None), **REVISIONS
        )
    with pytest.raises(ValueError, match="immutable"):
        import_patients(FHIR, tmp_path / "patients", CUTOFF, "main", "main")


def test_registry_snapshot_is_frozen_without_inventing_reviewed_rules(tmp_path):
    source = tmp_path / "trial.json"
    source.write_text(
        json.dumps(
            {
                "protocolSection": {
                    "identificationModule": {"nctId": "NCT00000001"},
                    "eligibilityModule": {
                        "eligibilityCriteria": (
                            "Inclusion Criteria:\n- A documented condition"
                        ),
                        "minimumAge": "18 Years",
                    },
                }
            }
        )
    )
    trial = import_trial(source, tmp_path / "trials")
    assert all(not criterion.reviewed_mapping for criterion in trial.criteria)
    assert any("minimumAge" in criterion.predicate for criterion in trial.criteria)
    saved = Trial.model_validate_json(
        (tmp_path / "trials/NCT00000001-trial.json").read_text()
    )
    assert saved == trial
    with pytest.raises(FileExistsError):
        import_trial(source, tmp_path / "trials")
