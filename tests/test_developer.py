import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from host_ai_subagent.config import ToolServer, load_developer_settings
from host_ai_subagent.toolbox import _environment

FIXTURE = Path(__file__).with_name("fixture_tool.py")


def test_example_enables_local_tools_and_keeps_git_off():
    settings = load_developer_settings(Path("examples/developer.toml"))
    enabled = {tool.name for tool in settings.tools if tool.enabled}
    assert {"filesystem", "fetch", "thinking", "duckdb"} <= enabled
    assert {tool.name for tool in settings.tools if not tool.enabled} >= {
        "git",
        "github",
        "docker",
        "sandbox",
    }
    github = next(tool for tool in settings.tools if tool.name == "github")
    assert github.env_pass == ["GITHUB_PERSONAL_ACCESS_TOKEN"]
    assert settings.llama.model == "Qwen4-35B-A3B"


def test_npx_ignores_a_dead_npmrc_proxy(monkeypatch):
    for key in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
        monkeypatch.delenv(key, raising=False)
    spec = ToolServer(name="filesystem", command="npx", args=["-y", "pkg"])
    env = _environment(spec)
    assert env["npm_config_proxy"] == "null"
    assert env["npm_config_https_proxy"] == "null"


def test_workspace_flag_points_at_the_open_project(tmp_path):
    config = tmp_path / "tool" / "developer.toml"
    config.parent.mkdir()
    lines = Path("examples/developer.toml").read_text(encoding="utf-8").splitlines()
    config.write_text(
        "\n".join(line for line in lines if not line.startswith("workspace = ")),
        encoding="utf-8",
    )
    project = tmp_path / "project"
    project.mkdir()
    settings = load_developer_settings(config, project)
    assert settings.workspace == project.resolve()
    assert settings.state_dir == (config.parent / "state").resolve()
    with pytest.raises(ValueError):
        load_developer_settings(config, Path("/"))
    with pytest.raises(FileNotFoundError):
        load_developer_settings(config, tmp_path / "missing")
    with pytest.raises(KeyError):
        load_developer_settings(config)


def test_rejects_a_shell_command(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = tmp_path / "developer.toml"
    config.write_text(
        'workspace = "workspace"\n[[tools]]\nname = "files"\ncommand = "npx -y"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="executable"):
        load_developer_settings(config)


def test_report_hides_tool_text_from_the_lead(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "note.txt").write_text("LINEBODY_SECRET\n", encoding="utf-8")

    class Fixture(BaseHTTPRequestHandler):
        posts = 0

        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/slots":
                return self.reply([{"id": 0, "is_processing": False}])
            assert self.path == "/props"
            self.reply(
                {
                    "model_alias": "fixture",
                    "default_generation_settings": {"n_ctx": 4096},
                }
            )

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("/input_tokens"):
                return self.reply({"input_tokens": 180})
            Fixture.posts += 1
            tool_messages = [
                message["content"]
                for message in body["messages"]
                if message["role"] == "tool"
            ]
            if not tool_messages:
                finish, message = "tool_calls", {
                    "tool_calls": [
                        {
                            "id": "read",
                            "function": {
                            "name": "workspace_read_lines",
                            "arguments": json.dumps({"path": "note.txt"}),
                            },
                        }
                    ]
                }
            else:
                assert "1|LINEBODY_SECRET" in tool_messages[0]
                finish, message = "stop", {"content": "note.txt line 1 holds the value."}
            self.reply({"choices": [{"finish_reason": finish, "message": message}]})

        def log_message(self, fmt, *args):
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        config = _config(tmp_path, server.server_port)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            report = asyncio.run(_call(config))
        finally:
            server.shutdown()
            worker.join()
    assert report["status"] == "completed"
    assert report["summary"] == "note.txt line 1 holds the value."
    assert "LINEBODY_SECRET" not in json.dumps(report)
    assert report["paths"] == ["note.txt"]
    assert report["evidence"][0]["path"] == "note.txt"
    assert report["evidence"][0]["from_line"] == report["evidence"][0]["to_line"] == 1
    assert len(report["evidence"][0]["sha256"]) == 64
    assert report["calls"] == [{"name": "workspace_read_lines", "ok": True}]
    journal = (tmp_path / "state" / "runs.jsonl").read_text(encoding="utf-8")
    assert report["run_id"] in journal
    assert "LINEBODY_SECRET" not in journal
    assert report["metrics"]["input_tokens"] == 360
    assert report["metrics"]["tool_calls"] == 1
    assert report["report_chars"] < 800
    assert Fixture.posts == 2


def test_audit_hides_mutating_tools_and_blocks_writes(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "note.txt").write_text("AUDIT_VALUE\n", encoding="utf-8")
    seen_tools = []

    class Fixture(BaseHTTPRequestHandler):
        posts = 0

        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/slots":
                return self.reply([{"id": 0, "is_processing": False}])
            assert self.path == "/props"
            self.reply(
                {
                    "model_alias": "fixture",
                    "default_generation_settings": {"n_ctx": 4096},
                }
            )

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("/input_tokens"):
                return self.reply({"input_tokens": 120})
            Fixture.posts += 1
            seen_tools.append(
                {tool["function"]["name"] for tool in body.get("tools", [])}
            )
            tool_messages = [
                message["content"]
                for message in body["messages"]
                if message["role"] == "tool"
            ]
            if not tool_messages:
                finish, message = "tool_calls", {
                    "tool_calls": [
                        {
                            "id": "write",
                            "function": {
                                "name": "files_write_file",
                                "arguments": json.dumps(
                                    {"path": "note.txt", "content": "CHANGED"}
                                ),
                            },
                        }
                    ]
                }
            elif len(tool_messages) == 1:
                assert "read_only_mode" in tool_messages[0]
                finish, message = "tool_calls", {
                    "tool_calls": [
                        {
                            "id": "read",
                            "function": {
                                "name": "workspace_read_lines",
                                "arguments": json.dumps({"path": "note.txt"}),
                            },
                        }
                    ]
                }
            else:
                assert "1|AUDIT_VALUE" in tool_messages[1]
                finish, message = "stop", {"content": "note.txt line 1 is clean."}
            self.reply({"choices": [{"finish_reason": finish, "message": message}]})

        def log_message(self, fmt, *args):
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        config = _config(tmp_path, server.server_port)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            report = asyncio.run(_audit_call(config))
        finally:
            server.shutdown()
            worker.join()
    assert report["status"] == "completed"
    assert report["calls"] == [
        {"name": "files_write_file", "ok": False},
        {"name": "workspace_read_lines", "ok": True},
    ]
    assert report["evidence"][0]["path"] == "note.txt"
    assert (workspace / "note.txt").read_text(encoding="utf-8") == "AUDIT_VALUE\n"
    assert all("files_write_file" not in names for names in seen_tools)
    assert all("run_check" not in names for names in seen_tools)
    assert Fixture.posts == 3


def test_required_tool_failure_does_not_call_the_model(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_PERSONAL_ACCESS_TOKEN", raising=False)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    class Fixture(BaseHTTPRequestHandler):
        posts = 0

        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/slots":
                return self.reply([{"id": 0, "is_processing": False}])
            self.reply(
                {
                    "model_alias": "fixture",
                    "default_generation_settings": {"n_ctx": 4096},
                }
            )

        def do_POST(self):
            json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("/chat/completions"):
                Fixture.posts += 1
            self.reply({"input_tokens": 10})

        def log_message(self, fmt, *args):
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        config = tmp_path / "developer.toml"
        config.write_text(
            'workspace = "workspace"\n[llama]\n'
            f'base_url = "http://127.0.0.1:{server.server_port}"\n'
            'model = "fixture"\ncontext_tokens = 4096\n'
            "max_tokens = 512\nreasoning_budget_tokens = 256\n"
            "[limits]\ntimeout_seconds = 10\nmax_turns = 4\nmax_tool_calls = 4\n"
            '[[tools]]\nname = "github"\nrequired = true\ncommand = "npx"\n'
            'args = ["-y", "unused"]\nenv_pass = ["GITHUB_PERSONAL_ACCESS_TOKEN"]\n',
            encoding="utf-8",
        )
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            report = asyncio.run(_call(config))
        finally:
            server.shutdown()
            worker.join()
    assert report["status"] == "error"
    assert report["reason"] == "tool_server_unavailable"
    assert report["unavailable"] == ["github"]
    assert Fixture.posts == 0


def test_busy_llama_slot_does_not_generate(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    class Fixture(BaseHTTPRequestHandler):
        posts = 0

        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/slots":
                return self.reply([{"id": 0, "is_processing": True}])
            self.reply(
                {
                    "model_alias": "fixture",
                    "default_generation_settings": {"n_ctx": 4096},
                }
            )

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            Fixture.posts += 1
            self.reply({"input_tokens": 10})

        def log_message(self, fmt, *args):
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        config = tmp_path / "developer.toml"
        config.write_text(
            'workspace = "workspace"\n[llama]\n'
            f'base_url = "http://127.0.0.1:{server.server_port}"\n'
            'model = "fixture"\ncontext_tokens = 4096\n'
            "max_tokens = 512\nreasoning_budget_tokens = 256\n"
            "[limits]\ntimeout_seconds = 10\nmax_turns = 4\nmax_tool_calls = 4\n"
            '[[tools]]\nname = "files"\nrequired = true\ncommand = "missing-tool-bin"\n',
            encoding="utf-8",
        )
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            status, report = asyncio.run(_status_and_develop(config))
        finally:
            server.shutdown()
            worker.join()
    assert status["ready"] and status["slot_busy"] is True
    assert report["status"] == "busy"
    assert report["reason"] == "llama_slot_busy"
    assert Fixture.posts == 0


def _config(tmp_path, port):
    config = tmp_path / "developer.toml"
    config.write_text(
        'workspace = "workspace"\nstate_dir = "state"\n[llama]\n'
        f'base_url = "http://127.0.0.1:{port}"\n'
        'model = "fixture"\ncontext_tokens = 4096\n'
        "max_tokens = 512\nreasoning_budget_tokens = 256\n"
        "[limits]\ntimeout_seconds = 10\nmax_turns = 4\nmax_tool_calls = 4\n"
        "[[tools]]\nname = \"files\"\nrequired = true\n"
        f"command = {json.dumps(sys.executable)}\n"
        f"args = [{json.dumps(str(FIXTURE))}]\n",
        encoding="utf-8",
    )
    return config


async def _status_and_develop(config):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "host_ai_subagent.developer", "--config", str(config)],
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
    )
    async with (
        asyncio.timeout(20),
        stdio_client(params) as (reader, writer),
        ClientSession(reader, writer) as session,
    ):
        await session.initialize()
        status = await session.call_tool("developer_status")
        result = await session.call_tool("develop", {"task": "Read note.txt."})
        return status.structured_content, result.structured_content


async def _audit_call(config):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "host_ai_subagent.developer", "--config", str(config)],
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
    )
    async with (
        asyncio.timeout(20),
        stdio_client(params) as (reader, writer),
        ClientSession(reader, writer) as session,
    ):
        await session.initialize()
        tools = await session.list_tools()
        audit = next(tool for tool in tools.tools if tool.name == "audit")
        assert audit.annotations.read_only_hint is True
        result = await session.call_tool(
            "audit", {"task": "Audit note.txt for defects."}
        )
        assert not result.is_error
        return result.structured_content


async def _call(config):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "host_ai_subagent.developer", "--config", str(config)],
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
    )
    async with (
        asyncio.timeout(20),
        stdio_client(params) as (reader, writer),
        ClientSession(reader, writer) as session,
    ):
        await session.initialize()
        tools = await session.list_tools()
        assert {tool.name for tool in tools.tools} == {
            "developer_status",
            "develop",
            "audit",
        }
        status = await session.call_tool("developer_status")
        assert status.structured_content["ready"]
        assert status.structured_content["slot_busy"] is False
        assert status.structured_content["tools"]
        result = await session.call_tool(
            "develop", {"task": "Read note.txt and report the value."}
        )
        assert not result.is_error
        return result.structured_content
