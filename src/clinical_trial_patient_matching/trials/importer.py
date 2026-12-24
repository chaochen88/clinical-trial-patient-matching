"""Import a reviewed Trial JSON or ClinicalTrials.gov registry snapshot."""

import argparse
import json
import re
from pathlib import Path

from clinical_trial_patient_matching.assessment.engine import Criterion, Trial
from clinical_trial_patient_matching.domain.identity import digest
from clinical_trial_patient_matching.infrastructure.paths import data_directory
from clinical_trial_patient_matching.trials.extraction import bullets


def import_trial(source, output):
    source, output = Path(source), Path(output)
    value = json.loads(source.read_text(encoding="utf-8"))
    if "trial_version" in value:
        trial = Trial.model_validate(value)
    else:
        protocol = value["protocolSection"]
        eligibility = protocol["eligibilityModule"]
        trial = Trial(
            trial_id=protocol["identificationModule"]["nctId"],
            trial_version=digest(value),
            source_reference=str(source.resolve()),
            criteria=[
                Criterion(
                    criterion_id=part["source_bullet_id"],
                    criterion_type=part["criterion_type"],
                    predicate=part["text"],
                )
                for part in bullets(eligibility["eligibilityCriteria"])
                if part["criterion_type"]
            ],
        )
        # Registry text does not authorize executable numeric or temporal mappings.
        # Additional metadata remains visible as an unresolved inclusion predicate.
        metadata = {
            k: eligibility[k]
            for k in ("minimumAge", "maximumAge", "sex")
            if eligibility.get(k)
        }
        if metadata:
            trial.criteria.append(
                Criterion(
                    criterion_id="registry-demographics",
                    criterion_type="inclusion",
                    predicate=json.dumps(metadata, sort_keys=True),
                )
            )
    if not re.fullmatch(r"NCT\d{8}", trial.trial_id):
        raise ValueError("The application requires a valid NCT trial ID")
    output.mkdir(parents=True, exist_ok=True)
    destination = output / f"{trial.trial_id}-trial.json"
    with destination.open("x", encoding="utf-8") as handle:
        handle.write(trial.model_dump_json(indent=2))
    return trial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?")
    parser.add_argument("--nct-id", help="Freeze this trial directly from AACT")
    parser.add_argument("--output", type=Path, default=data_directory() / "trials")
    args = parser.parse_args()
    if bool(args.source) == bool(args.nct_id):
        parser.error("Provide a source file or --nct-id, exclusively")
    if args.nct_id:
        from clinical_trial_patient_matching.infrastructure.review_store import (
            ReviewStore,
        )
        from clinical_trial_patient_matching.workers.screening_jobs import (
            CoordinatorStore,
            ScreeningRequest,
        )

        trial = CoordinatorStore(ReviewStore()).load_trial(
            ScreeningRequest(trial_id=args.nct_id, trial_source="postgresql")
        )
        args.output.mkdir(parents=True, exist_ok=True)
        with (args.output / f"{trial.trial_id}-trial.json").open(
            "x", encoding="utf-8"
        ) as handle:
            handle.write(trial.model_dump_json(indent=2))
    else:
        trial = import_trial(args.source, args.output)
    print(json.dumps({"trial_id": trial.trial_id, "output": str(args.output)}))


if __name__ == "__main__":
    main()
