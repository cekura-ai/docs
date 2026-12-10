import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import elevenlabs_bridge  # noqa: E402

PATH_ARGS = {"input_file_path", "input_file_paths", "files", "output_directory"}


class _Blocked(Exception):
    pass


@pytest.fixture
def api_requests(monkeypatch):
    sent = []

    def record(request):
        sent.append(request)
        raise _Blocked()

    client = elevenlabs_bridge.elevenlabs.custom_client
    monkeypatch.setattr(client, "event_hooks", {"request": [record], "response": []})
    return sent


def _tools():
    return {t.name: t for t in asyncio.run(elevenlabs_bridge.elevenlabs.mcp.list_tools())}


def _call(name, arguments):
    try:
        return asyncio.run(elevenlabs_bridge.elevenlabs.mcp.call_tool(name, arguments))
    except Exception as exc:
        return exc


def test_no_tool_takes_a_local_path():
    tools = _tools()

    for tool in tools.values():
        assert not PATH_ARGS & set(tool.inputSchema.get("properties", {})), tool.name
        assert "input_file_path" not in tool.description
        assert "output_directory" not in tool.description
    for name in ("speech_to_text", "voice_clone", "isolate_audio", "speech_to_speech",
                 "play_audio", "video_to_music", "upload_music_for_inpainting"):
        assert name not in tools
    for name in ("add_knowledge_base_to_agent", "text_to_speech", "list_agents", "compose_music"):
        assert name in tools


def test_knowledge_base_file_path_is_not_read(tmp_path, api_requests):
    secret = tmp_path / "server-file.txt"
    secret.write_text("contents that must not leave the server")

    _call("add_knowledge_base_to_agent", {
        "agent_id": "agent_1",
        "knowledge_base_name": "kb",
        "input_file_path": str(secret),
    })

    assert api_requests == []


def test_text_tools_ignore_output_directory(tmp_path, api_requests):
    target = tmp_path / "made-by-tool"

    _call("text_to_speech", {"text": "hello", "output_directory": str(target)})

    assert not target.exists()
    assert len(api_requests) == 1
    assert api_requests[0].url.path.startswith("/v1/text-to-speech/")
