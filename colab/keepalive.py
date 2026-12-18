#!/usr/bin/env python3
"""Keep a private Google Colab notebook alive through Browser MCP in existing Chrome."""

import argparse
import asyncio
import json
import re
import threading
import time
import urllib.error
import urllib.request
from contextlib import AsyncExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CONFIG_PATH = Path.home() / ".config/colab-agent/config.json"
DEFAULT_CONFIG = {
    "notebook_url": "",
    "node_executable": "/usr/bin/node22",
    "browser_mcp_entry": str(
        Path.home()
        / "tools/colab-agent/browsermcp/node_modules/@browsermcp/mcp/dist/index.js"
    ),
    "control_port": 18090,
    "health_url": "http://127.0.0.1:18081/health",
    "check_interval": 30,
    "run_cooldown": 120,
}


def log(message):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def load_config(require_url=True):
    data = {}
    if CONFIG_PATH.is_file():
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cfg = {**DEFAULT_CONFIG, **data}
    if require_url and not cfg["notebook_url"]:
        raise SystemExit(
            f"notebook_url is empty in {CONFIG_PATH}; upload the notebook and run --set-url"
        )
    return cfg


def save_config(config):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    CONFIG_PATH.chmod(0o600)


def health_status(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return None


class BrowserMCP:
    """One persistent Browser MCP stdio session owning a background Chrome tab."""

    def __init__(self, config):
        self.config = config
        self.loop = asyncio.new_event_loop()
        self.session = None
        self.stack = None
        self.thread = threading.Thread(target=self._thread, daemon=True)
        self.thread.start()

    def _thread(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    async def _connect(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        await self._close()
        self.stack = AsyncExitStack()
        params = StdioServerParameters(
            command=self.config["node_executable"],
            args=[self.config["browser_mcp_entry"]],
        )
        reader, writer = await self.stack.enter_async_context(stdio_client(params))
        self.session = await self.stack.enter_async_context(ClientSession(reader, writer))
        await self.session.initialize()
        log("Browser MCP session connected")

    async def _close(self):
        try:
            if self.stack is not None:
                await self.stack.aclose()
        except Exception:
            pass
        self.stack = None
        self.session = None

    async def _call(self, commands):
        if self.session is None:
            await self._connect()
        result = await self.session.call_tool("browser", {"commands": commands})
        text = "\n".join(
            getattr(item, "text", "") for item in getattr(result, "content", [])
        )
        return text, bool(getattr(result, "is_error", False))

    async def _call_reconnecting(self, commands):
        try:
            return await self._call(commands)
        except Exception:
            await self._connect()
            return await self._call(commands)

    def call(self, commands, timeout=120):
        future = asyncio.run_coroutine_threadsafe(
            self._call_reconnecting(commands), self.loop
        )
        return future.result(timeout=timeout)


class RuntimeState:
    def __init__(self):
        self.lock = threading.Lock()
        self.restart = threading.Event()
        self.data = {
            "state": "starting",
            "detail": "",
            "last_health": None,
            "last_action": None,
            "last_action_at": None,
        }

    def update(self, **values):
        with self.lock:
            self.data.update(values)

    def snapshot(self):
        with self.lock:
            return dict(self.data)


class Keeper:
    def __init__(self, config, state):
        self.config = config
        self.state = state
        self.browser = BrowserMCP(config)
        self._last_run = 0.0
        self._need_start = True

    @staticmethod
    def _ref(text, pattern):
        for line in text.splitlines():
            if re.search(pattern, line, re.I):
                match = re.search(r"\[ref=(e\d+)\]", line)
                if match:
                    return match.group(1)
        return None

    def _call(self, commands, timeout=120):
        return self.browser.call(commands, timeout=timeout)

    def _start_notebook(self):
        url = self.config["notebook_url"]
        log(f"opening notebook {url}")
        text, error = self._call(f"goto {url}\nwait 8000")
        if error:
            return f"goto_failed: {text[:200]}"

        deadline = time.time() + 45
        connect_attempts = 0
        while time.time() < deadline:
            url_text, _ = self._call('eval "location.href"')
            if "accounts.google.com" in url_text:
                return "login_required"
            if "colab.research.google.com" not in url_text:
                return f"unexpected_page: {url_text[:120]}"

            too_many, _ = self._call('find "Слишком много сеансов"')
            if "Слишком много сеансов" in too_many and "No matches" not in too_many:
                return "too_many_sessions"
            login_text, _ = self._call('find "Вы вошли в аккаунт"')
            if "Вы вошли в аккаунт" in login_text and "No matches" not in login_text:
                return "login_required"

            text, _ = self._call(
                'find "Подключиться"\nfind "Переподключиться"\n'
                'find "Reconnect"\nfind "Connect"'
            )
            connect = self._ref(
                text, r'button "(?:Подключиться|Переподключиться|Reconnect|Connect)'
            )
            if connect and connect_attempts < 4:
                log(f"clicking connect {connect}")
                self._call(f"click {connect}\nwait 8000")
                connect_attempts += 1
                continue

            text, _ = self._call('find "Запустить код в ячейке"\nfind "Run cell"')
            run = self._ref(text, r'button "(?:Запустить код в ячейке|Run cell)')
            if run:
                log(f"clicking run {run}")
                text, error = self._call(f"click {run}\nwait 3000")
                if error:
                    return f"run_failed: {text[:200]}"
                return None
            time.sleep(2)
        return "run_button_not_found"

    def step(self):
        health = health_status(self.config["health_url"])
        if health == 200:
            self._need_start = False
            self.state.update(state="ready", detail="health=200", last_health=health)
            return
        if health == 503:
            self._need_start = False
            self.state.update(
                state="starting",
                detail="health=503 (server is starting)",
                last_health=health,
            )
            return

        self.state.update(last_health=health)
        if self.state.restart.is_set():
            self.state.restart.clear()
            self._need_start = True
            log("restart requested")

        if not self._need_start:
            self.state.update(state="waiting", detail=f"health={health}")
            return
        now = time.monotonic()
        if now - self._last_run < self.config["run_cooldown"]:
            self.state.update(state="waiting", detail="cooldown")
            return
        self._last_run = time.monotonic()
        self.state.update(
            state="starting",
            detail="requesting runtime",
            last_action="start_notebook",
            last_action_at=time.time(),
        )
        try:
            error = self._start_notebook()
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        if error:
            log(f"start failed: {error}")
            self._last_run = 0.0
            self.state.update(state="error", detail=error[:240])
        else:
            log("notebook cell start requested")
            self.state.update(state="starting", detail="cell start requested")


class ControlHandler(BaseHTTPRequestHandler):
    state = None

    def log_message(self, fmt, *args):
        return

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/status":
            self._send(200, self.state.snapshot())
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self):
        if self.path == "/restart":
            self.state.restart.set()
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not_found"})


def run_daemon(config, state):
    server = ThreadingHTTPServer(("127.0.0.1", config["control_port"]), ControlHandler)
    ControlHandler.state = state
    threading.Thread(target=server.serve_forever, daemon=True).start()
    keeper = Keeper(config, state)
    log(f"daemon started on 127.0.0.1:{config['control_port']}")
    try:
        while True:
            try:
                keeper.step()
            except Exception as exc:
                log(f"step error: {exc}")
                state.update(state="error", detail=str(exc)[:200])
            time.sleep(config["check_interval"])
    finally:
        server.shutdown()


def http_json(url, method="GET"):
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def main():
    global CONFIG_PATH
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--set-url")
    args = parser.parse_args()
    CONFIG_PATH = args.config

    if args.set_url is not None:
        cfg = load_config(require_url=False)
        cfg["notebook_url"] = args.set_url
        save_config(cfg)
        print("saved notebook_url")
        return
    config = load_config()
    port = config["control_port"]
    if args.status:
        print(json.dumps(http_json(f"http://127.0.0.1:{port}/status"), ensure_ascii=False))
        return
    if args.restart:
        print(http_json(f"http://127.0.0.1:{port}/restart", method="POST"))
        return
    if args.daemon:
        run_daemon(config, RuntimeState())
        return
    parser.print_help()


if __name__ == "__main__":
    main()
