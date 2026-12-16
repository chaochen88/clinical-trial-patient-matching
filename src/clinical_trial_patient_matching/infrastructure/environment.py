"""Explicit local environment loading shared by command-line adapters."""

from dotenv import load_dotenv

from clinical_trial_patient_matching.infrastructure.paths import PROJECT_ROOT


def load_environment():
    load_dotenv(PROJECT_ROOT / ".env")
