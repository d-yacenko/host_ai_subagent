#!/usr/bin/env bash
# Install the Kaggle developer as a standalone tool.
# Layout: <target>/venv, <target>/developer.toml, <target>/state.
# The package is installed from the current commit; uncommitted edits are not included.
# An existing developer.toml is left in place.
set -euo pipefail

source_dir=$(cd "$(dirname "$0")/.." && pwd)
target=${1:-"$HOME/tools/host-ai-kaggle"}
commit=$(git -C "$source_dir" rev-parse HEAD)

mkdir -p "$target/state"
python3 -m venv "$target/venv"
"$target/venv/bin/python" -m pip install -q --force-reinstall "git+file://$source_dir@$commit"

if [ ! -f "$target/developer.toml" ]; then
  python3 - "$source_dir" "$target" << 'PY'
import pathlib, sys
source, target = map(pathlib.Path, sys.argv[1:])
text = (source / "examples/kaggle-developer.toml").read_text(encoding="utf-8")
text = "\n".join(
    line for line in text.splitlines() if not line.startswith("workspace = ")
) + "\n"
command = str(source / "kaggle-devstral/ensure.sh")
text = text.replace('command = "kaggle-devstral/ensure.sh"', f'command = "{command}"', 1)
(target / "developer.toml").write_text(text, encoding="utf-8")
print("wrote developer.toml; set llama.api_key_file before the first call")
PY
fi

"$target/venv/bin/host-ai-developer" --help > /dev/null
echo "installed $commit"
echo "command: $target/venv/bin/host-ai-developer --workspace <project>"
