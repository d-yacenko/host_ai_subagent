import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from host_ai_subagent.config import LlamaSettings, WakeSettings, load_developer_settings
from host_ai_subagent.developer import Developer
from host_ai_subagent.inference import Llama
from host_ai_subagent.wake import ensure_awake


def test_wake_failure_does_not_call_the_model(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = tmp_path / "developer.toml"
    config.write_text(
        'workspace = "workspace"\n[llama]\n'
        'base_url = "http://127.0.0.1:9"\n'
        'model = "fixture"\ncontext_tokens = 4096\n'
        "max_tokens = 512\nreasoning_budget_tokens = 256\n"
        "[limits]\ntimeout_seconds = 10\n"
        '[[tools]]\nname = "files"\ncommand = "true"\n'
        '[wake]\ncommand = "false"\ntimeout_seconds = 5\n',
        encoding="utf-8",
    )
    developer = Developer(load_developer_settings(config))

    class Provider:
        def check(self):
            raise AssertionError("model was called")

    report = asyncio.run(developer.develop(Provider(), "inspect the project", "coding"))
    assert report.status == "error"
    assert report.reason == "wake_failed"


def test_wake_timeout(tmp_path):
    wake = WakeSettings(command="sleep", args=["30"], timeout_seconds=5)
    assert ensure_awake(wake) == "wake_timeout"


def test_api_key_file_sends_bearer_without_logging_it(tmp_path):
    secret = tmp_path / "env.json"
    secret.write_text(json.dumps({"api_key": "test-token"}), encoding="utf-8")
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["authorization"] = self.headers.get("Authorization")
            body = json.dumps(
                {"model_alias": "fixture", "default_generation_settings": {"n_ctx": 4096}}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        settings = LlamaSettings(
            base_url=f"http://127.0.0.1:{server.server_port}",
            api_key_file=secret,
            model="fixture",
            context_tokens=4096,
            max_tokens=512,
            reasoning_budget_tokens=256,
        )

        async def check():
            import httpx

            async with httpx.AsyncClient(trust_env=False) as client:
                await Llama(settings, client).check()

        try:
            asyncio.run(check())
        finally:
            server.shutdown()
            worker.join()
    assert seen["authorization"] == "Bearer test-token"
