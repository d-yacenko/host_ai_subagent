import json
import os
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

WORK_DIR = os.environ.get("AGENT_WORK_DIR", "/content/agent")
MODEL_DIR = os.path.join(WORK_DIR, "models")
MODEL_REPO = "unsloth/gemma-4-26B-A4B-it-GGUF"
MODEL_FILE = "gemma-4-26B-A4B-it-UD-Q4_K_M.gguf"
MODEL_PATH = os.path.join(MODEL_DIR, MODEL_FILE)
LLAMA_PORT = 8081
PROXY_PORT = 8090
MODEL_ALIAS = "Gemma-4-26B-A4B"

os.makedirs(MODEL_DIR, exist_ok=True)


def find_config_dir():
    candidates = [
        os.environ.get("AGENT_CONFIG_DIR", ""),
        "/content/config",
        os.path.join(WORK_DIR, "config"),
        "/content/drive/MyDrive/colab-agent",
    ]
    found = []
    for root in candidates:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, _, files in os.walk(root):
            found.append(dirpath + ": " + ",".join(sorted(files)))
            if "env.json" in files and "tunnel_key" in files:
                print("[CONFIG]", dirpath, flush=True)
                return dirpath
    print("[CONFIG] checked:\n" + "\n".join(found), flush=True)
    raise FileNotFoundError("env.json and tunnel_key are not in the config directory")


CONFIG_DIR = find_config_dir()
with open(os.path.join(CONFIG_DIR, "env.json"), encoding="utf-8") as handle:
    ENV = json.load(handle)

API_KEY = ENV["api_key"]
IDLE_TIMEOUT = int(ENV.get("idle_timeout_sec", 900))
CTX_SIZE = int(ENV.get("ctx_size", 32768))

state = {
    "last_activity": time.time(),
    "shutdown": threading.Event(),
    "active_requests": 0,
    "ready": False,
    "lock": threading.Lock(),
}


def run(cmd):
    print("[CMD]", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


LLAMA_TAG = "b13435"
LLAMA_ARCHIVE = f"llama-{LLAMA_TAG}-bin-ubuntu-cuda-12.8-x64.tar.gz"
LLAMA_URL = (
    "https://github.com/ggml-org/llama.cpp/releases/download/"
    f"{LLAMA_TAG}/{LLAMA_ARCHIVE}"
)
CUDART_ARCHIVE = f"cudart-llama-{LLAMA_TAG}-bin-ubuntu-cuda-12.8-x64.tar.gz"
CUDART_URL = (
    "https://github.com/ggml-org/llama.cpp/releases/download/"
    f"{LLAMA_TAG}/{CUDART_ARCHIVE}"
)


TUNNEL_HOST = "87.242.102.48"
TUNNEL_USER = "user1"
TUNNEL_PORT = "18082"


def install_deps():
    print(subprocess.check_output(["free", "-h"], text=True), flush=True)
    print(subprocess.check_output(["nvidia-smi", "-L"], text=True), flush=True)
    try:
        subprocess.run(["ssh", "-V"], capture_output=True, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        raise RuntimeError("ssh client is missing")
    probe = subprocess.run(
        ["python3", "-c", "import huggingface_hub"],
        capture_output=True,
    )
    if probe.returncode != 0:
        run(["pip", "install", "-q", "--no-cache-dir", "huggingface_hub"])


def start_tunnel():
    source = os.path.join(CONFIG_DIR, "tunnel_key")
    key = os.path.join(WORK_DIR, "tunnel_key")
    shutil.copyfile(source, key)
    os.chmod(key, 0o600)
    proc = subprocess.Popen(
        [
            "ssh", "-i", key,
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=3",
            "-N",
            "-R", f"127.0.0.1:{TUNNEL_PORT}:127.0.0.1:{PROXY_PORT}",
            f"{TUNNEL_USER}@{TUNNEL_HOST}",
        ]
    )
    time.sleep(4)
    if proc.poll() is not None:
        raise RuntimeError("reverse tunnel exited")
    print("[TUNNEL] forwarded to sber", TUNNEL_PORT, flush=True)
    return proc


def ensure_model():
    if os.path.exists(MODEL_PATH):
        print("[MODEL] cached", flush=True)
        return
    print("[MODEL] downloading", MODEL_REPO, MODEL_FILE, flush=True)
    env = os.environ.copy()
    env["HF_HUB_DISABLE_XET"] = "1"
    subprocess.run(
        [
            "python3", "-c",
            "from huggingface_hub import hf_hub_download; "
            "hf_hub_download(repo_id=%r, filename=%r, local_dir=%r)"
            % (MODEL_REPO, MODEL_FILE, MODEL_DIR),
        ],
        check=True,
        env=env,
    )


def _place_cuda_runtime(lib_dir):
    cudart = os.path.join(WORK_DIR, CUDART_ARCHIVE)
    if not os.path.exists(cudart):
        print("[LLAMA] fetching CUDA runtime", flush=True)
        run(["curl", "-L", "--fail", "--retry", "3", "-o", cudart, CUDART_URL])
    cudart_root = os.path.join(WORK_DIR, "cudart")
    if not os.path.exists(cudart_root):
        os.makedirs(cudart_root, exist_ok=True)
        run(["tar", "-xzf", cudart, "-C", cudart_root])
    for dirpath, _, files in os.walk(cudart_root):
        for name in files:
            if ".so" not in name:
                continue
            dest = os.path.join(lib_dir, name)
            if not os.path.exists(dest):
                shutil.copy(os.path.join(dirpath, name), dest)
    os.environ["LD_LIBRARY_PATH"] = lib_dir + os.pathsep + os.environ.get(
        "LD_LIBRARY_PATH", ""
    )


def ensure_llama_server():
    archive = os.path.join(WORK_DIR, LLAMA_ARCHIVE)
    if not os.path.exists(archive):
        run(["curl", "-L", "--fail", "--retry", "3", "-o", archive, LLAMA_URL])
        run(["tar", "-xzf", archive, "-C", WORK_DIR])
    for dirpath, _, files in os.walk(WORK_DIR):
        if "llama-server" not in files or "cudart" in dirpath.split(os.sep):
            continue
        bin_path = os.path.join(dirpath, "llama-server")
        os.chmod(bin_path, 0o755)
        _place_cuda_runtime(dirpath)
        libraries = sorted(name for name in os.listdir(dirpath) if ".so" in name)
        print("[LLAMA] libraries", " ".join(libraries), flush=True)
        print("[LLAMA] missing", _missing_libraries(bin_path) or "none", flush=True)
        return bin_path
    raise RuntimeError("llama-server binary was not in the release archive")


def _missing_libraries(bin_path):
    listed = subprocess.run(["ldd", bin_path], capture_output=True, text=True)
    return [
        line.strip()
        for line in listed.stdout.splitlines()
        if "not found" in line
    ]


def gpu_count():
    listed = subprocess.run(
        ["nvidia-smi", "--list-gpus"], capture_output=True, text=True, check=True
    )
    return len([line for line in listed.stdout.splitlines() if line.strip()])


def start_llama(bin_path):
    count = gpu_count()
    cmd = [
        bin_path, "-m", MODEL_PATH, "--alias", MODEL_ALIAS,
        "-ngl", "99", "-np", "1",
        "-c", str(CTX_SIZE), "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
        "-fa", "on", "--jinja", "--host", "127.0.0.1", "--port", str(LLAMA_PORT),
        "--api-key", API_KEY,
    ]
    if count >= 2:
        cmd.extend(["--tensor-split", "0.5,0.5"])
    print("[LLAMA] starting", MODEL_ALIAS, "gpus", count, "ctx", CTX_SIZE, flush=True)
    log = open("/tmp/llama-server.log", "w", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=log, stderr=log)
    request = Request(
        f"http://127.0.0.1:{LLAMA_PORT}/health",
        headers={"Authorization": f"Bearer {API_KEY}"},
    )
    for _ in range(600):
        if proc.poll() is not None:
            log.flush()
            tail = open("/tmp/llama-server.log", encoding="utf-8", errors="replace").read()[-2000:]
            print(tail, flush=True)
            raise RuntimeError("llama-server exited")
        try:
            with urlopen(request, timeout=2) as response:
                if response.status == 200:
                    print("[LLAMA] ready", flush=True)
                    return proc
        except Exception:
            time.sleep(2)
    raise RuntimeError("llama-server health timed out")


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        print("[PROXY]", self.address_string(), fmt % args, flush=True)

    def _authorized(self):
        return self.headers.get("Authorization", "") == f"Bearer {API_KEY}"

    def _send_json(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _touch(self):
        with state["lock"]:
            state["last_activity"] = time.time()

    def _handle_control(self):
        if self.path.split("?", 1)[0] == "/health":
            with state["lock"]:
                idle = round(time.time() - state["last_activity"], 1)
                active = state["active_requests"]
            code = 200 if state["ready"] else 503
            self._send_json(code, {"status": "ok" if code == 200 else "starting", "idle_sec": idle, "active_requests": active})
            return True
        if self.path.split("?", 1)[0] == "/shutdown":
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return True
            self._send_json(200, {"status": "shutting_down"})
            threading.Thread(
                target=lambda: (time.sleep(1), state["shutdown"].set()),
                daemon=True,
            ).start()
            return True
        return False

    def _proxy(self):
        if self._handle_control():
            return
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        self._touch()
        length = int(self.headers.get("Content-Length", 0))
        data = self.rfile.read(length) if length else None
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in ("host", "content-length", "connection")
        }
        request = Request(
            f"http://127.0.0.1:{LLAMA_PORT}{self.path}",
            data=data,
            headers=headers,
            method=self.command,
        )
        with state["lock"]:
            state["active_requests"] += 1
        try:
            with urlopen(request, timeout=600) as response:
                self.send_response(response.status)
                for key, value in response.headers.items():
                    if key.lower() in ("transfer-encoding", "connection", "content-length"):
                        continue
                    self.send_header(key, value)
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    chunk = response.read(4096)
                    if not chunk:
                        break
                    self._touch()
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except HTTPError as exc:
            body = exc.read()
            self.send_response(exc.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (URLError, BrokenPipeError, ConnectionResetError) as exc:
            print("[PROXY] error", exc, flush=True)
        finally:
            with state["lock"]:
                state["active_requests"] -= 1
                state["last_activity"] = time.time()

    do_GET = _proxy
    do_POST = _proxy
    do_OPTIONS = _proxy


def watchdog():
    while not state["shutdown"].is_set():
        with state["lock"]:
            idle = time.time() - state["last_activity"]
            active = state["active_requests"]
        if active == 0 and idle >= IDLE_TIMEOUT:
            print("[WATCHDOG] idle", round(idle), "seconds", flush=True)
            state["shutdown"].set()
            break
        time.sleep(10)


def main():
    install_deps()
    server = ThreadingHTTPServer(("127.0.0.1", PROXY_PORT), ProxyHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    tunnel = start_tunnel()
    bin_path = ensure_llama_server()
    probe = subprocess.run([bin_path, "--help"], capture_output=True, text=True)
    help_text = (probe.stdout + probe.stderr)[-1500:]
    print("[LLAMA] help", probe.returncode, help_text, flush=True)
    if probe.returncode != 0 and "usage" not in help_text.lower():
        raise RuntimeError("llama-server does not start")
    ensure_model()
    llama_proc = start_llama(bin_path)
    with state["lock"]:
        state["last_activity"] = time.time()
        state["ready"] = True
    threading.Thread(target=watchdog, daemon=True).start()
    print("[READY] via sber", TUNNEL_PORT, "idle", IDLE_TIMEOUT, flush=True)
    try:
        state["shutdown"].wait()
    finally:
        print("[SHUTDOWN]", flush=True)
        server.shutdown()
        tunnel.terminate()
        llama_proc.terminate()
        try:
            llama_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            llama_proc.kill()


if __name__ == "__main__":
    main()
