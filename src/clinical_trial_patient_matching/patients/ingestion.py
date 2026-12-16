"""Import FHIR bundles or normalized profiles into an application collection."""

import argparse
import json
import re
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from clinical_trial_patient_matching.domain.identity import digest
from clinical_trial_patient_matching.infrastructure.paths import data_directory
from clinical_trial_patient_matching.patients.profiles import Profile
from clinical_trial_patient_matching.retrieval.documents import (
    build_document,
    profiles_from_fhir,
)


def source_payloads(source):
    """Read each Synthea bundle without extracting archives or retaining raw files."""
    if source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as archive:
            for name in sorted(archive.namelist()):
                if name.endswith(".json"):
                    yield name, json.loads(archive.read(name))
    else:
        paths = sorted(source.glob("*.json")) if source.is_dir() else [source]
        for path in paths:
            yield str(path), json.loads(path.read_text(encoding="utf-8"))


def import_patients(
    source, output, assessment_time, encoder_revision=None, reranker_revision=None
):
    """Publish a new collection atomically; never replace existing patient data."""
    source, output = Path(source).resolve(), Path(output).resolve()
    if assessment_time.utcoffset() is None:
        raise ValueError("Assessment time must be timezone-aware")
    if not all(
        isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision)
        for revision in (encoder_revision, reranker_revision)
    ):
        raise ValueError(
            "Provide immutable 40-character encoder and reranker revisions"
        )
    if output.exists() and any(output.iterdir()):
        raise ValueError(
            "Output collection already contains data; choose a new directory"
        )
    profiles = {}
    sources = []
    for filename, value in source_payloads(source):
        if "profile_version" in value:
            extracted = [Profile.model_validate(value)]
        elif value.get("resourceType") == "Bundle":
            extracted = profiles_from_fhir(value, assessment_time, "Synthea-FHIR-R4")
        else:
            raise ValueError(
                f"Expected a Synthea FHIR Bundle or normalized profile: {filename}"
            )
        sources.append({"filename": filename, "content_hash": digest(value)})
        for profile in extracted:
            if not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", profile.patient_id
            ):
                raise ValueError("Patient ID is not safe for collection storage")
            if profile.patient_id in profiles:
                raise ValueError("Duplicate patient identity in import")
            profiles[profile.patient_id] = profile
    if not profiles:
        raise ValueError("No patient profiles could be produced")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="patient-import-", dir=output.parent
    ) as temporary:
        staging = Path(temporary) / "collection"
        (staging / "profiles").mkdir(parents=True)
        versions = []
        with (staging / "documents.jsonl").open("w", encoding="utf-8") as documents:
            for patient_id, profile in sorted(profiles.items()):
                (staging / "profiles" / f"{patient_id}.json").write_text(
                    profile.model_dump_json(indent=2), encoding="utf-8"
                )
                document = build_document(profile, assessment_time)
                documents.write(document.model_dump_json() + "\n")
                versions.append((patient_id, document.document_version))
        manifest = {
            "schema_version": "patient-collection-v1",
            "assessment_time": assessment_time.isoformat(),
            "patients": len(profiles),
            "corpus_version": digest(versions),
            "sources": sources,
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        (staging / "models.json").write_text(
            json.dumps(
                {
                    "encoder_revision": encoder_revision,
                    "reranker_revision": reranker_revision,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        if output.exists():
            output.rmdir()  # Only an empty directory is ever removed.
        staging.rename(output)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--assessment-time", type=datetime.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, default=data_directory() / "patients")
    parser.add_argument(
        "--encoder-revision", required=True, help="Pinned embedding-model revision"
    )
    parser.add_argument(
        "--reranker-revision", required=True, help="Pinned reranker revision"
    )
    args = parser.parse_args()
    manifest = import_patients(
        args.source,
        args.output,
        args.assessment_time,
        args.encoder_revision,
        args.reranker_revision,
    )
    print(json.dumps({"patients": manifest["patients"], "output": str(args.output)}))


if __name__ == "__main__":
    main()
