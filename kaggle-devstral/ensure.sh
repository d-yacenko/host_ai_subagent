#!/usr/bin/env bash
# Start the Kaggle Devstral session when it is off, then wait until /health is ready.
# The laptop reaches sber through the user service kaggle-devstral-tunnel.
set -euo pipefail

root=$(cd "$(dirname "$0")" && pwd)
health="http://127.0.0.1:18081/health"

http_code() {
  curl -sS -m 5 -o /dev/null -w '%{http_code}' "$health" 2>/dev/null || echo 000
}

code=$(http_code)
if [[ "$code" != "200" && "$code" != "503" ]]; then
  export KAGGLE_API_TOKEN
  KAGGLE_API_TOKEN=$(tr -d '\n' < "$HOME/.kaggle/access_token")
  "$HOME/.local/bin/kaggle" kernels push -p "$root" --accelerator NvidiaTeslaT4
fi

deadline=$((SECONDS + 2400))
while (( SECONDS < deadline )); do
  if [[ "$(http_code)" == "200" ]]; then
    exit 0
  fi
  sleep 10
done
exit 1
