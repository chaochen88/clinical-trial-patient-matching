import pytest
from fastapi.testclient import TestClient

from clinical_trial_patient_matching.api.app import create_app
from clinical_trial_patient_matching.infrastructure import access

ORIGIN = "https://example.test"
LOGIN = {"username": "admin", "password": "a" * 32}


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setenv("SCREENING_ENV", "production")
    monkeypatch.setenv("ADMIN_PASSWORD", LOGIN["password"])
    monkeypatch.setenv("COORDINATOR_PASSWORD", "c" * 32)
    monkeypatch.setenv("SITE_ORIGIN", ORIGIN)
    now = [0]
    monkeypatch.setattr(access, "monotonic", lambda: now[0])
    with TestClient(
        create_app(object()), base_url=ORIGIN, headers={"Origin": ORIGIN}
    ) as client:
        yield client, now


def test_background_reads_cannot_extend_login(session):
    client, clock = session
    assert client.get("/session", auth=("admin", LOGIN["password"])).status_code == 401
    assert (
        client.post(
            "/login", json=LOGIN, headers={"Origin": "https://other.test"}
        ).status_code
        == 403
    )
    assert client.post("/login", json={**LOGIN, "password": "wrong"}).status_code == 401
    cookie = client.post("/login", json=LOGIN).headers["set-cookie"].lower()
    assert all(v in cookie for v in ["httponly", "secure", "samesite=strict"])
    clock[0] = 1799
    assert client.get("/").status_code == 200
    assert client.get("/session").json()["remaining_ms"] == 1000
    clock[0] = 1800
    assert client.post("/session").status_code == 401
    assert client.get("/api/coordinator/catalog").status_code == 401
    assert client.get("/").url.path == "/login"


def test_interaction_extends_and_logout_revokes(session):
    client, clock = session
    client.post("/login", json=LOGIN)
    clock[0] = 1500
    assert client.post("/session").json()["remaining_ms"] == 1800000
    clock[0] = 1801
    assert client.get("/session").json()["remaining_ms"] == 1499000
    old = client.cookies.get("__Host-screening")
    assert client.post("/logout").status_code == 200
    assert (
        client.get(
            "/session", headers={"cookie": "__Host-screening=" + old}
        ).status_code
        == 401
    )
