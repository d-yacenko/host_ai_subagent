import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_stdio_round_trip_with_llama_fixture(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "facts.py").write_text("VALUE = 241\n", encoding="utf-8")
    (workspace / "unrelated.txt").write_text(
        "unrelated fixture content\n", encoding="utf-8"
    )

    class Fixture(BaseHTTPRequestHandler):
        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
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
            assert self.path == "/v1/chat/completions"
            results = [
                json.loads(message["content"])
                for message in body["messages"]
                if message["role"] == "tool"
            ]
            if not results:
                finish, message = self.call("find_files", {"query": "facts"})
            elif len(results) == 1:
                assert results[0]["paths"] == ["facts.py"]
                finish, message = self.call("read_lines", {"path": "facts.py"})
            else:
                assert results[1]["lines"] == ["VALUE = 241"]
                assert all(
                    "unrelated fixture content" not in str(message)
                    for message in body["messages"]
                )
                finish, message = "stop", {"content": "facts.py:1 assigns VALUE = 241."}
            self.reply({"choices": [{"finish_reason": finish, "message": message}]})

        @staticmethod
        def call(name, arguments):
            return "tool_calls", {
                "tool_calls": [
                    {
                        "id": name,
                        "function": {
                            "name": name,
                            "arguments": json.dumps(arguments),
                        },
                    }
                ]
            }

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        config = tmp_path / "test.toml"
        config.write_text(
            'workspace = "workspace"\n[llama]\n'
            f'base_url = "http://127.0.0.1:{server.server_port}"\n'
            'model = "fixture"\ncontext_tokens = 4096\nmax_tokens = 512\nreasoning_budget_tokens = 256\n',
            encoding="utf-8",
        )
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            asyncio.run(call_subagent(config))
        finally:
            server.shutdown()
            worker.join()


async def call_subagent(config):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "host_ai_subagent", "--config", str(config)],
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
    )
    async with (
        asyncio.timeout(15),
        stdio_client(params) as (reader, writer),
        ClientSession(reader, writer) as session,
    ):
        await session.initialize()
        tools = await session.list_tools()
        assert {tool.name for tool in tools.tools} == {
            "subagent_status",
            "analyze_workspace",
        }
        status = await session.call_tool("subagent_status")
        assert status.structured_content["ready"]
        result = await session.call_tool(
            "analyze_workspace", {"task": "Find the value in facts."}
        )
        assert not result.is_error
        report = result.structured_content
        assert report["status"] == "completed"
        assert report["summary"] == "facts.py:1 assigns VALUE = 241."
        assert report["evidence"][0]["path"] == "facts.py"
        assert report["metrics"]["turns"] == 3
        assert report["metrics"]["tool_calls"] == 2
