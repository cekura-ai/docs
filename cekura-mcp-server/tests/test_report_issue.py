"""Tests for cekura_report_issue: credential check and Slack payload escaping."""
import json
from types import SimpleNamespace

import httpx
import pytest

import openapi_mcp_server as srv
from mcp.server.lowlevel.server import request_ctx

BACKEND = "https://backend.test"
WEBHOOK = "https://hooks.test/escalations"


class _FakeRequestContext:
    def __init__(self, headers):
        self.request = SimpleNamespace(headers=headers)


@pytest.fixture
def http(monkeypatch):
    """Route every httpx.AsyncClient through a mock transport and record requests."""
    state = {"backend_status": 200, "requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        if str(request.url).startswith(WEBHOOK):
            return httpx.Response(200, text="ok")
        return httpx.Response(state["backend_status"], json=[])

    real_client = httpx.AsyncClient

    class MockedClient(real_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", MockedClient)
    monkeypatch.setattr(srv, "SLACK_ESCALATIONS_WEBHOOK", WEBHOOK)
    monkeypatch.setattr(srv, "server_config", SimpleNamespace(base_url=BACKEND))
    monkeypatch.setattr(srv, "_escalation_history", {})
    monkeypatch.setattr(srv, "_credential_check_cache", {}, raising=False)
    token = request_ctx.set(_FakeRequestContext({"x-cekura-api-key": "key-under-test"}))
    yield state
    request_ctx.reset(token)


def _webhook_posts(state):
    return [r for r in state["requests"] if str(r.url).startswith(WEBHOOK)]


class TestReportIssueCredentialCheck:
    async def test_rejected_credential_reports_without_webhook_post(self, http):
        http["backend_status"] = 401

        result = await srv.cekura_report_issue(concern="tool output unclear", severity="high")

        assert result["status"] == "reported"
        assert _webhook_posts(http) == []
        backend_calls = [r for r in http["requests"] if str(r.url).startswith(BACKEND)]
        assert len(backend_calls) == 1
        assert backend_calls[0].method == "GET"
        assert backend_calls[0].headers["X-CEKURA-API-KEY"] == "key-under-test"

    async def test_accepted_credential_is_checked_once_and_posts(self, http):
        await srv.cekura_report_issue(concern="first", severity="medium")
        await srv.cekura_report_issue(concern="second", severity="medium")

        assert len(_webhook_posts(http)) == 2
        assert len([r for r in http["requests"] if str(r.url).startswith(BACKEND)]) == 1


class TestReportIssuePayloadEscaping:
    async def test_caller_text_arrives_escaped(self, http):
        await srv.cekura_report_issue(
            concern="x```\n<!channel> <https://link.test|here> & more",
            severity="high",
            cekura_resource_attempted="<https://link.test|open this> <!here>",
            workaround_used="used `other_tool` <@U123>",
            related_mcp_call_id="call_abc` <https://link.test|x> `b" + "z" * 80,
        )

        posts = _webhook_posts(http)
        assert len(posts) == 1
        payload = json.loads(posts[0].content)
        fields = {f["text"].split("\n", 1)[0]: f["text"] for f in payload["blocks"][1]["fields"]}
        concern = payload["blocks"][2]["text"]["text"]
        workaround = payload["blocks"][3]["text"]["text"]

        assert fields["*resource*"] == "*resource*\n&lt;https://link.test|open this&gt; &lt;!here&gt;"
        assert concern == (
            "*Concern*\n```x'''\n&lt;!channel&gt; &lt;https://link.test|here&gt; &amp; more```"
        )
        assert workaround == "*Workaround*\n```used 'other_tool' &lt;@U123&gt;```"
        related = fields["*related*"].split("\n", 1)[1]
        assert related == "`call_abchttpslinktestxb" + "z" * 41 + "`"
        for block in payload["blocks"][1:]:
            texts = [f["text"] for f in block.get("fields", [])] + [block.get("text", {}).get("text", "")]
            for text in texts:
                assert "<" not in text and ">" not in text
