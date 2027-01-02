"""X-CEKURA-BASE-URL may only select a backend from the allowed list."""
import pytest
import uvicorn
from starlette.testclient import TestClient

import openapi_mcp_server as srv


@pytest.fixture
def override_on(monkeypatch):
    monkeypatch.setattr(srv, "_ALLOW_BASE_URL_OVERRIDE", True)


@pytest.mark.parametrize("value,backend", [
    ("https://api.cekura.ai", "https://api.cekura.ai"),
    ("https://api.in.cekura.ai/", "https://api.in.cekura.ai"),
    (" HTTPS://API.EU.CEKURA.AI ", "https://api.eu.cekura.ai"),
])
def test_regional_backends_are_accepted(override_on, value, backend):
    assert srv._requested_backend({"X-CEKURA-BASE-URL": value}) == backend


@pytest.mark.parametrize("value", [
    "http://169.254.170.2/v2/metadata?",
    "http://127.0.0.1:8001",
    "http://10.0.0.1",
    "https://example.com",
    "http://api.cekura.ai",
    "https://api.cekura.ai:8443",
    "https://api.cekura.ai.example.com",
    "https://api.cekura.ai@example.com",
    "https://example.com/https://api.cekura.ai",
    "https://api.cekura.ai/../admin",
    "https://api.cekura.ai#",
    "https://api.cekura.ai?",
    "https://docs.cekura.ai",
    "https://api.cekura.ai, https://example.com",
])
def test_any_other_backend_is_refused(override_on, value):
    with pytest.raises(srv.BackendNotAllowedError):
        srv._requested_backend({"X-CEKURA-BASE-URL": value})


@pytest.mark.parametrize("headers", [{}, {"X-CEKURA-BASE-URL": ""}, {"X-CEKURA-BASE-URL": "  "}])
def test_no_header_keeps_the_default_backend(override_on, headers):
    assert srv._requested_backend(headers) is None


def test_the_header_is_ignored_when_the_override_is_off(monkeypatch):
    monkeypatch.setattr(srv, "_ALLOW_BASE_URL_OVERRIDE", False)
    assert srv._requested_backend({"X-CEKURA-BASE-URL": "https://example.com"}) is None


def test_the_server_refuses_the_request_before_calling_any_backend(override_on, monkeypatch):
    apps = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: apps.append(app))
    monkeypatch.setattr("sys.argv", ["openapi_mcp_server.py"])
    monkeypatch.setattr(srv, "create_client", lambda *args, **kwargs: pytest.fail("called a backend"))
    srv.main()

    with TestClient(apps[0]) as client:
        response = client.post("/mcp", headers={
            "Host": "localhost",
            "X-CEKURA-API-KEY": "test-api-key",
            "X-CEKURA-BASE-URL": "http://169.254.170.2",
        }, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "user_organizations_list", "arguments": {}},
        })

    assert response.status_code == 400
    assert response.json()["error_description"] == "X-CEKURA-BASE-URL is not an allowed backend"
