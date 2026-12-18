#!/usr/bin/env bash
# Install the developer subagent as a standalone tool.
# Layout: <target>/venv, <target>/developer.toml, <target>/state.
# The package is installed from the current commit; uncommitted edits are not included.
set -euo pipefail

source_dir=$(cd "$(dirname "$0")/.." && pwd)
target=${1:-"$HOME/tools/host-ai-developer"}
commit=$(git -C "$source_dir" rev-parse HEAD)

mkdir -p "$target/state"
python3 -m venv "$target/venv"
"$target/venv/bin/python" -m pip install -q --force-reinstall "git+file://$source_dir@$commit"

if [ ! -f "$target/developer.toml" ]; then
  grep -v '^workspace = ' "$source_dir/examples/developer.toml" > "$target/developer.toml"
fi

"$target/venv/bin/host-ai-developer" --help > /dev/null
echo "installed $commit"
echo "command: $target/venv/bin/host-ai-developer --workspace <project>"
