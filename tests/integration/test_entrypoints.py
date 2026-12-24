"""Installed commands work outside the repository, using canonical entry points."""

import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "module",
    [
        "clinical_trial_patient_matching",
        "clinical_trial_patient_matching.patients.ingestion",
        "clinical_trial_patient_matching.trials.importer",
        "clinical_trial_patient_matching.trials.extraction",
        "clinical_trial_patient_matching.assessment.engine",
        "evaluations.experiments.run_evaluation",
    ],
)
def test_help_from_another_working_directory(module, tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", module, "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout
    assert "RuntimeWarning" not in result.stderr
