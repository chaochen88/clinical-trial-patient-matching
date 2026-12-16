"""Screen one prepared patient against a frozen trial from the command line."""

import argparse
import json
from datetime import datetime
from pathlib import Path

from clinical_trial_patient_matching.application.screening import screen_patient
from clinical_trial_patient_matching.assessment.engine import (
    Trial,
    anthropic_interpreter,
)
from clinical_trial_patient_matching.infrastructure.paths import data_directory
from clinical_trial_patient_matching.patients.profiles import Profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--assessment-time", type=datetime.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, default=data_directory() / "reports")
    parser.add_argument("--model", help="Opt in to live narrative interpretation")
    args = parser.parse_args()
    profile = Profile.model_validate_json(args.profile.read_text(encoding="utf-8"))
    trial = Trial.model_validate_json(args.trial.read_text(encoding="utf-8"))
    report = screen_patient(
        profile,
        trial,
        args.assessment_time,
        interpreter=anthropic_interpreter(args.model) if args.model else None,
        configuration={"model": args.model or "deterministic"},
    )
    args.output.mkdir(parents=True, exist_ok=True)
    destination = args.output / f"{report.report_key}.json"
    destination.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(json.dumps({"overall": report.overall, "report": str(destination)}))
