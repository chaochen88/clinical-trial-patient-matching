"""Application configuration, health checks and read-only AACT access."""

from contextlib import contextmanager
from types import SimpleNamespace

from fastapi.testclient import TestClient

from clinical_trial_patient_matching.api.app import create_app
from clinical_trial_patient_matching.infrastructure import paths
from clinical_trial_patient_matching.workers import screening_jobs as coordinator


def test_configured_data_location_is_independent_of_process_directory(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("SCREENING_DATA_DIR", "storage")
    monkeypatch.chdir(tmp_path.parent)
    assert paths.data_directory() == tmp_path / "storage"
    service = coordinator.CoordinatorStore(SimpleNamespace())
    assert service.data == tmp_path / "storage"


def test_http_health_and_database_readiness_are_distinct():
    @contextmanager
    def unavailable():
        raise ConnectionError("private connection detail")
        yield

    client = TestClient(create_app(SimpleNamespace(connection=unavailable)))
    assert client.get("/health").json() == {"status": "ok", "version": "0.2.0"}
    response = client.get("/ready")
    assert response.status_code == 503
    assert "private" not in response.text


def test_aact_is_read_only_and_uses_its_own_connection(monkeypatch):
    connections = []
    statements = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, parameters):
            statements.append((query, parameters))
            return SimpleNamespace(
                fetchone=lambda: (
                    "NCT00000001",
                    "Synthetic registry fixture",
                    "Inclusion Criteria:\n- A documented condition",
                    "18 Years",
                    None,
                )
            )

    def connect(dsn, **options):
        connections.append((dsn, options))
        return Connection()

    monkeypatch.setenv("AACT_DATABASE_URL", "postgresql://registry/aact")
    monkeypatch.setattr(coordinator.psycopg, "connect", connect)
    service = coordinator.CoordinatorStore(
        SimpleNamespace(dsn="postgresql://application/screening")
    )
    trial = service.load_trial(coordinator.ScreeningRequest(trial_id="NCT00000001"))
    assert trial.trial_id == "NCT00000001"
    assert connections[0][0] == "postgresql://registry/aact"
    assert connections[0][1]["options"] == "-c default_transaction_read_only=on"
    assert statements[0][1] == ("NCT00000001",)
    assert all(query.startswith("SELECT") for query, _ in statements)
