"""The real MCP HTTP transport rejects invalid credentials before tool discovery."""

import json
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

import openapi_mcp_server as server
import transport_auth


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(server, "mcp", FastMCP(
        "auth-check-test", stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    ))
    monkeypatch.setattr(server, "server_config", SimpleNamespace(base_url="https://api.test"))
    original_client = httpx.AsyncClient
    upstream = {"status": None}

    def respond(request):
        assert request.url == "https://api.test/user/mcp/auth-check/"
        if upstream["status"] is not None:
            return httpx.Response(upstream["status"])
        valid = request.headers.get("authorization") == "Bearer valid-test-user"
        valid |= request.headers.get("x-cekura-api-key") == "valid-test-key"
        return httpx.Response(204 if valid else 401)

    def api_client(**kwargs):
        return original_client(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(transport_auth.httpx, "AsyncClient", api_client)
    server.mcp.add_tool(lambda: "ok", name="auth_regression_probe")
    with TestClient(server.create_http_app()) as http:
        yield http, upstream


def list_tools(client, headers=None, method="tools/list"):
    http, _ = client
    return http.post(
        "/mcp", headers={"Accept": "application/json, text/event-stream", **(headers or {})},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": (
            {"protocolVersion": "2024-11-05", "capabilities": {},
             "clientInfo": {"name": "auth-regression-test", "version": "1.0"}}
            if method == "initialize" else {}
        )},
    )


def test_missing_invalid_and_public_anon_credentials_cannot_discover_tools(client):
    for headers in (
        {}, {"Authorization": "Bearer "},
        {"Authorization": "Bearer invalid-test-token"},
        {"Authorization": "Bearer public-anon-key"},
        {"X-CEKURA-API-KEY": "invalid-test-key"},
        {"Authorization": "Bearer invalid-test-token", "X-CEKURA-API-KEY": "valid-test-key"},
    ):
        for method in ("initialize", "tools/list"):
            response = list_tools(client, headers, method)
            assert response.status_code == 401
            assert "www-authenticate" in response.headers
            assert "auth_regression_probe" not in response.text


def test_valid_user_and_api_key_can_discover_tools(client):
    for headers in ({"Authorization": "Bearer valid-test-user"}, {"X-CEKURA-API-KEY": "valid-test-key"}):
        assert list_tools(client, headers, "initialize").status_code == 200
        response = list_tools(client, headers)
        assert response.status_code == 200
        data = response.text
        if data.startswith("event:"):
            data = next(line[6:] for line in data.splitlines() if line.startswith("data: "))
        assert "auth_regression_probe" in [tool["name"] for tool in json.loads(data)["result"]["tools"]]


def test_revocation_outage_and_discovery_behavior(client):
    http, upstream = client
    headers = {"Authorization": "Bearer valid-test-user"}
    assert list_tools(client, headers).status_code == 200
    upstream["status"] = 401
    assert list_tools(client, headers).status_code == 401
    for status in (302, 404, 500):
        upstream["status"] = status
        response = list_tools(client, headers)
        assert response.status_code == 503
        assert "auth_regression_probe" not in response.text
    assert http.get("/mcp/health").status_code == 200
    assert http.get("/mcp/.well-known/oauth-protected-resource").status_code == 200
