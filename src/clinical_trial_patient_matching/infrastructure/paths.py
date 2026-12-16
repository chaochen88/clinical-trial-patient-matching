"""Development workspace and installed package resource locations."""

import os
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = PACKAGE_ROOT.parents[1]


def data_directory():
    """Resolve runtime storage when called, after environment loading."""
    path = Path(os.getenv("SCREENING_DATA_DIR") or PROJECT_ROOT / "data").expanduser()
    return (path if path.is_absolute() else PROJECT_ROOT / path).resolve()
