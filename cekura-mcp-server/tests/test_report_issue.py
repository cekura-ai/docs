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


class TestReportIssueBearerAndCache:
    async def test_bearer_session_is_checked_on_organizations_and_posts(self, http):
        token = request_ctx.set(_FakeRequestContext({"authorization": "Bearer session-token"}))
        try:
            result = await srv.cekura_report_issue(concern="tool output unclear", severity="high")
        finally:
            request_ctx.reset(token)

        assert result["status"] == "reported"
        backend_calls = [r for r in http["requests"] if str(r.url).startswith(BACKEND)]
        assert [r.url.path for r in backend_calls] == ["/user/organizations/"]
        assert backend_calls[0].headers["Authorization"] == "Bearer session-token"
        assert len(_webhook_posts(http)) == 1

    async def test_api_key_is_still_checked_on_projects(self, http):
        await srv.cekura_report_issue(concern="tool output unclear", severity="high")

        backend_calls = [r for r in http["requests"] if str(r.url).startswith(BACKEND)]
        assert [r.url.path for r in backend_calls] == ["/user/v1/projects/"]

    async def test_cache_full_of_fresh_entries_stays_bounded(self, http):
        now = srv.time.monotonic()
        for i in range(srv._CREDENTIAL_CHECK_CACHE_MAX):
            srv._credential_check_cache[(f"cred-{i}", "api_key", BACKEND)] = (True, now)

        await srv.cekura_report_issue(concern="tool output unclear", severity="high")

        assert len(srv._credential_check_cache) == srv._CREDENTIAL_CHECK_CACHE_MAX
        assert ("cred-0", "api_key", BACKEND) not in srv._credential_check_cache


class TestReportIssuePayloadEscaping:
    async def test_escaping_cannot_push_blocks_past_slack_limits(self, http):
        await srv.cekura_report_issue(
            concern="&" * 2000,
            severity="high",
            cekura_resource_attempted="<" * 500,
            workaround_used=">" * 1000,
        )

        payload = json.loads(_webhook_posts(http)[0].content)
        fields = {f["text"].split("\n", 1)[0]: f["text"] for f in payload["blocks"][1]["fields"]}
        concern = payload["blocks"][2]["text"]["text"]
        workaround = payload["blocks"][3]["text"]["text"]

        assert len(fields["*resource*"]) <= 2000
        assert len(concern) <= 3000 and len(workaround) <= 3000
        assert concern.endswith("&amp;```")
        assert fields["*resource*"].endswith("&lt;")
        assert workaround.endswith("&gt;```")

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
