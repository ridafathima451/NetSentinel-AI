import pytest
from fastapi import HTTPException
from sqlalchemy.exc import OperationalError

from app.db.session import get_db


def test_root_endpoint(client):
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["service"] == "NetSentinel AI"

def test_health_check(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] in ["online", "degraded"]
    assert "version" in data
    assert data["database_connected"] is True

def test_system_status(client):
    response = client.get("/api/system/status")
    assert response.status_code == 200
    data = response.json()
    assert "inventory" in data
    assert "monitoring" in data
    assert data["monitoring"]["status"] == "DISCONNECTED"
    assert data["database"]["type"] == "sqlite"


def test_system_status_reports_database_failure_instead_of_empty_inventory(client):
    class BrokenSession:
        def execute(self, _query):
            raise OperationalError(
                "SELECT 1",
                {},
                RuntimeError("private connection detail"),
            )

        def rollback(self):
            pass

    def broken_db():
        yield BrokenSession()

    client.app.dependency_overrides[get_db] = broken_db
    response = client.get("/api/system/status")
    assert response.status_code == 503
    assert "temporarily unavailable" in response.json()["detail"]
    assert "private connection detail" not in response.text


def test_cors_allows_configured_frontend_origin(client):
    response = client.options(
        "/api/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_health_returns_safe_unavailable_response_when_database_fails(client):
    class BrokenSession:
        def execute(self, _query):
            raise RuntimeError("private connection detail")

        def rollback(self):
            pass

    def broken_db():
        yield BrokenSession()

    client.app.dependency_overrides[get_db] = broken_db
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.json()["detail"] == "Database is temporarily unavailable."
    assert "private connection detail" not in response.text
