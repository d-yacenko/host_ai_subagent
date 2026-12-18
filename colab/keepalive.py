#!/usr/bin/env python3
"""Headless Chromium keepalive for a private Google Colab notebook."""

import argparse
import json
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CONFIG_PATH = Path.home() / ".config/colab-agent/config.json"
DEFAULT_CONFIG = {
    "notebook_url": "",
    "chrome_profile": str(Path.home() / ".config/colab-agent/chrome-profile"),
    "chrome_executable": "/usr/bin/google-chrome",
    "control_port": 18090,
    "health_url": "http://127.0.0.1:18081/health",
    "check_interval": 30,
    "run_cooldown": 120,
    "headless": True,
}


def log(message):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def load_config():
    if CONFIG_PATH.is_file():
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    else:
        data = {}
    cfg = {**DEFAULT_CONFIG, **data}
    if not cfg["notebook_url"]:
        raise SystemExit(
            f"notebook_url is empty in {CONFIG_PATH}; set it after uploading the notebook"
        )
    return cfg


def save_config(config):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    CONFIG_PATH.chmod(0o600)


def http_json(url, method="GET", timeout=10):
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def health_status(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return None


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
            "running": False,
        }

    def update(self, **values):
        with self.lock:
            self.data.update(values)
            self.data["last_health"] = health_status_global[0]

    def snapshot(self):
        with self.lock:
            return dict(self.data)


health_status_global = [None]


class Keeper:
    def __init__(self, config, state, headless=None):
        self.config = config
        self.state = state
        self.headless = config["headless"] if headless is None else headless
        self._pw = None
        self._context = None
        self._page = None
        self._last_run = 0.0
        self._need_start = True

    def close(self):
        for item in (self._context, self._pw):
            try:
                if item is not None:
                    item.close() if hasattr(item, "close") else item.stop()
            except Exception:
                pass
        self._context = None
        self._pw = None
        self._page = None

    def browser(self):
        from playwright.sync_api import sync_playwright

        if self._context is not None:
            return self._context
        profile = Path(self.config["chrome_profile"]).expanduser()
        profile.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        self._context = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            executable_path=self.config["chrome_executable"],
            headless=self.headless,
            viewport={"width": 1440, "height": 950},
            locale="en-US",
            args=[
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-dev-shm-usage",
                "--password-store=basic",
            ],
        )
        self._context.add_init_script(
            """
            setInterval(() => {
              window.dispatchEvent(new Event('focus'));
              document.dispatchEvent(new MouseEvent('mousemove', {bubbles: true}));
            }, 60000);
            """
        )
        pages = self._context.pages
        self._page = pages[0] if pages else self._context.new_page()
        self._page.on("dialog", lambda dialog: dialog.accept())
        self._page.goto(
            self.config["notebook_url"], wait_until="domcontentloaded", timeout=90000
        )
        self._need_start = True
        log("browser opened notebook")
        return self._context

    def page(self):
        self.browser()
        if self._page is None or self._page.is_closed():
            pages = self._context.pages
            self._page = pages[0] if pages else self._context.new_page()
        if "colab.research.google.com" not in self._page.url:
            try:
                self._page.goto(
                    self.config["notebook_url"],
                    wait_until="domcontentloaded",
                    timeout=90000,
                )
                self._need_start = True
            except Exception as exc:
                log(f"goto failed: {exc}")
        return self._page

    def _click_any_button(self, patterns):
        page = self.page()
        for name in patterns:
            try:
                locator = page.get_by_role("button", name=re.compile(name, re.I))
                count = locator.count()
                for index in range(min(count, 4)):
                    item = locator.nth(index)
                    if item.is_visible():
                        item.click(timeout=5000)
                        text = item.inner_text().strip()
                        log(f"clicked button {text!r}")
                        return text
            except Exception:
                continue
        return None

    def _is_running(self):
        page = self.page()
        selectors = [
            'button[aria-label*="Stop cell execution" i]',
            'button[aria-label*="Interrupt execution" i]',
            'button[title*="Stop cell execution" i]',
            '[data-tooltip*="Stop cell execution" i]',
        ]
        for selector in selectors:
            try:
                if page.locator(selector).count() > 0:
                    return True
            except Exception:
                pass
        try:
            if page.get_by_text(re.compile("Stop cell execution|Interrupt execution", re.I)).count() > 0:
                return True
        except Exception:
            pass
        return False

    def _run_cell(self):
        page = self.page()
        # Prefer the notebook cell run button or keyboard shortcut.
        for selector in (
            'button[aria-label="Run cell"]',
            '[data-tooltip="Run cell"]',
            'button[title="Run cell"]',
        ):
            try:
                locator = page.locator(selector).first
                if locator.count() > 0 and locator.is_visible():
                    locator.click(timeout=5000)
                    log("clicked Run cell")
                    return True
            except Exception:
                pass
        try:
            cell = page.locator("div.cell").first
            if cell.count() > 0:
                cell.click(position={"x": 400, "y": 120}, timeout=5000)
            page.keyboard.press("Control+F9")
            log("pressed Control+F9 (Run all cells)")
            return True
        except Exception as exc:
            log(f"run cell failed: {exc}")
            return False

    def step(self):
        page = self.page()
        url = page.url
        if "accounts.google.com" in url or "ServiceLogin" in url:
            self.state.update(state="login_required", detail=url[:160])
            return
        if "colab.research.google.com" not in url:
            self.state.update(state="not_notebook", detail=url[:160])
            return

        clicked = self._click_any_button(
            [
                r"^Reconnect$",
                r"^Connect$",
                r"^Run anyway$",
                r"^Got it$",
                r"^OK$",
            ]
        )
        if clicked in {"Reconnect", "Connect"}:
            self._need_start = True
            time.sleep(3)
        elif clicked is not None:
            time.sleep(1)

        try:
            page.mouse.move(700 + (int(time.time()) % 100), 420)
        except Exception:
            pass

        code = health_status(self.config["health_url"])
        health_status_global[0] = code
        running = self._is_running()
        now = time.monotonic()
        if code == 200:
            self._need_start = False
            self.state.update(
                state="ready",
                detail="health=200",
                running=running,
            )
            return
        if code == 503:
            self._need_start = False
            self.state.update(
                state="starting",
                detail="health=503 (server is starting)",
                running=True,
            )
            return

        restart = self.state.restart.is_set()
        if restart:
            self.state.restart.clear()
            self._need_start = True
            log("restart requested")

        if (
            self._need_start
            and not running
            and now - self._last_run >= self.config["run_cooldown"]
        ):
            if self._run_cell():
                self._last_run = time.monotonic()
                self.state.update(
                    state="starting",
                    detail=f"run requested, health={code}",
                    last_action="run_cell",
                    last_action_at=time.time(),
                    running=True,
                )
        else:
            self.state.update(
                state="waiting",
                detail=f"health={code}, running={running}",
                running=running,
            )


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


def run_login(config, url=None):
    from playwright.sync_api import sync_playwright

    target = url or config["notebook_url"]
    if not target:
        target = "https://colab.research.google.com/"
    profile = Path(config["chrome_profile"]).expanduser()
    profile.mkdir(parents=True, exist_ok=True)
    log(f"opening visible Chrome with profile {profile}")
    log("log in to Google, open/upload the generated notebook, then press Ctrl+C")
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            executable_path=config["chrome_executable"],
            headless=False,
            viewport={"width": 1440, "height": 950},
            locale="en-US",
            args=[
                "--no-first-run",
                "--no-default-browser-check",
                "--password-store=basic",
            ],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(target, wait_until="domcontentloaded", timeout=90000)
        try:
            while True:
                time.sleep(5)
        except KeyboardInterrupt:
            log("closing login browser")
        finally:
            context.close()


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
                try:
                    keeper.close()
                except Exception:
                    pass
            time.sleep(config["check_interval"])
    finally:
        keeper.close()
        server.shutdown()


def main():
    global CONFIG_PATH
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--login", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--set-url")
    parser.add_argument("--url")
    args = parser.parse_args()
    CONFIG_PATH = args.config

    if args.set_url is not None:
        cfg = {**DEFAULT_CONFIG}
        if CONFIG_PATH.is_file():
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        cfg["notebook_url"] = args.set_url
        save_config(cfg)
        print("saved notebook_url")
        return
    if args.login:
        cfg = {**DEFAULT_CONFIG}
        if CONFIG_PATH.is_file():
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        run_login(cfg, args.url)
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
        state = RuntimeState()
        run_daemon(config, state)
        return
    parser.print_help()


if __name__ == "__main__":
    main()
