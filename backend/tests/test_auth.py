import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException
from starlette.websockets import WebSocketDisconnect

from app.core import auth
from app.core.config import settings
from app.core.limits import limit_heavy_requests


def _token(subject: str = "test-authorized-user", expires_at: int | None = None) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "iss": f"{settings.SUPABASE_URL}/auth/v1",
            "aud": settings.SUPABASE_JWT_AUDIENCE,
            "sub": subject,
            "role": "authenticated",
            "iat": now,
            "exp": expires_at if expires_at is not None else now + 3600,
        },
        settings.SUPABASE_JWT_SECRET,
        algorithm="HS256",
    )


def test_health_is_public_but_application_endpoints_require_auth(unauthenticated_client):
    assert unauthenticated_client.get("/api/health").status_code == 200
    assert unauthenticated_client.get("/api/datasets").status_code == 401
    assert unauthenticated_client.get("/api/system/status").status_code == 401
    assert unauthenticated_client.get("/").status_code == 401
    assert unauthenticated_client.get("/openapi.json").status_code == 404


def test_all_non_health_http_endpoints_require_auth(unauthenticated_client):
    protected_requests = [
        ("GET", "/api/system/status"),
        ("POST", "/api/datasets/upload"),
        ("GET", "/api/datasets"),
        ("GET", "/api/datasets/test-id/preview"),
        ("POST", "/api/datasets/generate-sample"),
        ("DELETE", "/api/datasets/test-id"),
        ("POST", "/api/analysis/run"),
        ("GET", "/api/analysis/dashboard"),
        ("GET", "/api/analysis/test-id/export-csv"),
        ("POST", "/api/models/train"),
        ("GET", "/api/models"),
        ("GET", "/api/models/test-id"),
        ("DELETE", "/api/models/test-id"),
        ("GET", "/api/alerts"),
        ("GET", "/api/alerts/test-id"),
        ("PATCH", "/api/alerts/test-id"),
        ("GET", "/api/investigations"),
        ("POST", "/api/investigations"),
        ("POST", "/api/investigations/auto-correlate"),
        ("GET", "/api/investigations/test-id"),
        ("PATCH", "/api/investigations/test-id"),
        ("POST", "/api/investigations/test-id/notes"),
        ("POST", "/api/assistant/query"),
        ("GET", "/api/reports/analysis/test-id/html"),
        ("GET", "/api/topology/test-id"),
        ("GET", "/api/monitoring/status"),
        ("GET", "/api/monitoring/interfaces"),
        ("POST", "/api/monitoring/start-simulation"),
        ("POST", "/api/monitoring/start-live"),
        ("POST", "/api/monitoring/stop"),
        ("GET", "/api/monitoring/telemetry"),
        ("GET", "/api/monitoring/windows-interface-telemetry/interfaces"),
        ("POST", "/api/monitoring/windows-interface-telemetry/start"),
        ("GET", "/api/monitoring/windows-interface-telemetry/latest"),
        ("POST", "/api/monitoring/windows-interface-telemetry/stop"),
    ]
    for method, path in protected_requests:
        kwargs = {"json": {}} if method in {"POST", "PATCH"} else {}
        if path == "/api/datasets/upload":
            kwargs = {"files": {"file": ("sample.csv", b"a,b\n1,2\n", "text/csv")}}
        response = unauthenticated_client.request(method, path, **kwargs)
        assert response.status_code == 401, f"{method} {path} is not protected"


def test_missing_invalid_expired_and_unauthorized_tokens_are_rejected(unauthenticated_client):
    assert unauthenticated_client.get("/api/datasets").status_code == 401
    assert unauthenticated_client.get(
        "/api/datasets",
        headers={"Authorization": "Bearer not-a-valid-jwt"},
    ).status_code == 401
    assert unauthenticated_client.get(
        "/api/datasets",
        headers={"Authorization": f"Bearer {_token(expires_at=int(time.time()) - 1)}"},
    ).status_code == 401
    assert unauthenticated_client.get(
        "/api/datasets",
        headers={"Authorization": f"Bearer {_token(subject='different-user')}"},
    ).status_code == 403


def test_authorized_supabase_access_token_is_accepted(unauthenticated_client):
    response = unauthenticated_client.get(
        "/api/datasets",
        headers={"Authorization": f"Bearer {_token()}"},
    )
    assert response.status_code == 200


def test_interface_telemetry_rejects_an_authenticated_but_unauthorized_user(
    unauthenticated_client,
):
    response = unauthenticated_client.get(
        "/api/monitoring/windows-interface-telemetry/latest",
        headers={"Authorization": f"Bearer {_token(subject='different-user')}"},
    )

    assert response.status_code == 403


def test_asymmetric_supabase_token_is_verified_through_jwks(monkeypatch):
    private_key = ec.generate_private_key(ec.SECP256R1())
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": f"{settings.SUPABASE_URL}/auth/v1",
            "aud": settings.SUPABASE_JWT_AUDIENCE,
            "sub": settings.SUPABASE_AUTHORIZED_USER_ID,
            "role": "authenticated",
            "iat": now,
            "exp": now + 3600,
        },
        private_key,
        algorithm="ES256",
        headers={"kid": "test-key"},
    )

    class SigningKey:
        key = private_key.public_key()

    class JwksClient:
        def get_signing_key_from_jwt(self, _token):
            return SigningKey()

    monkeypatch.setattr(settings, "SUPABASE_JWT_SECRET", None)
    monkeypatch.setattr(auth, "_jwks_client", lambda _url: JwksClient())
    assert auth.verify_access_token(token)["sub"] == settings.SUPABASE_AUTHORIZED_USER_ID


def test_resource_intensive_requests_are_serialized():
    occupied_slot = limit_heavy_requests()
    next(occupied_slot)
    with pytest.raises(HTTPException) as error:
        next(limit_heavy_requests())
    assert error.value.status_code == 429
    occupied_slot.close()


@pytest.mark.parametrize(
    ("subprotocols", "expected_code"),
    [
        ([], 4401),
        (["netsentinel-auth", "not-a-valid-jwt"], 4401),
        (["netsentinel-auth", _token(subject="different-user")], 4403),
    ],
)
def test_monitoring_websocket_rejects_missing_or_invalid_tokens(
    unauthenticated_client, subprotocols, expected_code
):
    with pytest.raises(WebSocketDisconnect) as disconnect:
        with unauthenticated_client.websocket_connect(
            "/api/monitoring/ws",
            subprotocols=subprotocols,
        ):
            pass
    assert disconnect.value.code == expected_code


def test_monitoring_websocket_accepts_authorized_token(unauthenticated_client):
    with unauthenticated_client.websocket_connect(
        "/api/monitoring/ws",
        subprotocols=["netsentinel-auth", _token()],
    ) as websocket:
        assert websocket.receive_json()["type"] == "INITIAL_STATE"
