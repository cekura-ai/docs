import contextvars
import inspect
import os
import tempfile

os.environ.setdefault("ELEVENLABS_API_KEY", "per-request")
os.environ.setdefault("ELEVENLABS_MCP_OUTPUT_MODE", "resources")
os.environ["ELEVENLABS_MCP_BASE_PATH"] = tempfile.mkdtemp(prefix="elevenlabs-mcp-")

from elevenlabs_mcp import server as elevenlabs
from mcp.server.fastmcp.tools import Tool

LOCAL_PATH_ARGS = {"input_file_path", "input_file_paths", "files", "output_directory"}

_request_key = contextvars.ContextVar("elevenlabs_api_key", default="")


def _inject_key(request):
    key = _request_key.get()
    if key:
        request.headers["xi-api-key"] = key


def _drop_arg_docs(description, names):
    lines = []
    skip_indent = None
    for line in description.splitlines():
        indent = len(line) - len(line.lstrip())
        if skip_indent is not None and line.strip() and indent > skip_indent:
            continue
        skip_indent = None
        if line.strip().split(" ", 1)[0].rstrip(":") in names:
            skip_indent = indent
            continue
        lines.append(line)
    return "\n".join(lines)


def _without_args(tool, names):
    fn = tool.fn
    signature = inspect.signature(fn)

    def call(**kwargs):
        return fn(**kwargs)

    call.__signature__ = signature.replace(
        parameters=[p for p in signature.parameters.values() if p.name not in names]
    )
    return Tool.from_function(
        call,
        name=tool.name,
        title=tool.title,
        description=_drop_arg_docs(tool.description, names),
        annotations=tool.annotations,
    )


def _remove_local_path_tools(tools):
    for name, tool in list(tools.items()):
        path_args = LOCAL_PATH_ARGS & set(tool.parameters.get("properties", {}))
        if not path_args:
            continue
        if path_args & set(tool.parameters.get("required", [])):
            del tools[name]
        else:
            tools[name] = _without_args(tool, path_args)


_remove_local_path_tools(elevenlabs.mcp._tool_manager._tools)
elevenlabs.custom_client.event_hooks = {"request": [_inject_key], "response": []}
elevenlabs.mcp.settings.stateless_http = True
app = elevenlabs.mcp.streamable_http_app()


def set_api_key(key):
    return _request_key.set(key)


def reset_api_key(token):
    _request_key.reset(token)


def lifespan(app):
    return elevenlabs.mcp.session_manager.run()
