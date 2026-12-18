#!/usr/bin/env bash
# Install the Colab keepalive environment and generate the private notebook.
set -euo pipefail

source_dir=$(cd "$(dirname "$0")/.." && pwd)
target=${1:-"$HOME/tools/colab-agent"}
config_dir="$HOME/.config/colab-agent"
config_file="$config_dir/config.json"

mkdir -p "$target" "$config_dir" "$HOME/.local/share/colab-agent" "$HOME/.config/systemd/user"
python3 -m venv "$target/venv"
"$target/venv/bin/python" -m pip install -q --upgrade "mcp==2.1.1"

browsermcp_node="$target/browsermcp/node_modules"
if [ ! -f "$browsermcp_node/@browsermcp/mcp/dist/index.js" ]; then
  entry=$(find "$HOME/.npm/_npx" -path '*/node_modules/@browsermcp/mcp/dist/index.js' 2>/dev/null | head -1 || true)
  if [ -n "$entry" ]; then
    cp -a "$(dirname "$(dirname "$(dirname "$entry")")")/." "$browsermcp_node/"
  else
    echo "Browser MCP package not found in npx cache; install @browsermcp/mcp@2.5.0 manually" >&2
    exit 1
  fi
fi

"$target/venv/bin/python" "$source_dir/colab/build_notebook.py"

if [ ! -f "$config_file" ]; then
  python3 - "$config_file" "$target" << 'PY'
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
target = Path(sys.argv[2])
data = {
    "notebook_url": "",
    "node_executable": "/usr/bin/node22",
    "browser_mcp_entry": str(target / "browsermcp/node_modules/@browsermcp/mcp/dist/index.js"),
    "control_port": 18090,
    "health_url": "http://127.0.0.1:18081/health",
    "check_interval": 30,
    "run_cooldown": 120,
}
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
path.chmod(0o600)
PY
fi

cat > "$HOME/.config/systemd/user/colab-agent.service" << EOF
[Unit]
Description=Colab Gemma agent keepalive (Browser MCP in Chrome)
After=network-online.target

[Service]
ExecStart=$target/venv/bin/python $source_dir/colab/keepalive.py --daemon
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload

echo "installed: $target"
echo "notebook: $HOME/.local/share/colab-agent/gemma-agent.ipynb"
echo "next: $target/venv/bin/python $source_dir/colab/keepalive.py --set-url '<Colab URL>'"
