#!/usr/bin/env bash
# Start the Kaggle Devstral session when it is off, then wait until /health is ready.
# The laptop reaches sber through the user service kaggle-devstral-tunnel.
set -euo pipefail

root=$(cd "$(dirname "$0")" && pwd)
health="http://127.0.0.1:18081/health"
kaggle="$HOME/.local/bin/kaggle"
kernel=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["id"])' "$root/kernel-metadata.json")

http_code() {
  curl -sS -m 5 -o /dev/null -w '%{http_code}' "$health" 2>/dev/null || true
}

kernel_status() {
  timeout 30 "$kaggle" kernels status "$kernel" 2>/dev/null || true
}

code=$(http_code)
if [[ "$code" != "200" && "$code" != "503" ]]; then
  status=$(kernel_status)
  if [[ "$status" == *QUEUED* || "$status" == *RUNNING* || "$status" == *PENDING* ]]; then
    : # already queued or starting; pushing again would restart the queue
  else
    export KAGGLE_API_TOKEN
    KAGGLE_API_TOKEN=$(tr -d '\n' < "$HOME/.kaggle/access_token")
    "$kaggle" kernels push -p "$root" --accelerator NvidiaTeslaT4
  fi
fi

deadline=$((SECONDS + ${ENSURE_TIMEOUT_SECONDS:-2400}))
while (( SECONDS < deadline )); do
  if [[ "$(http_code)" == "200" ]]; then
    exit 0
  fi
  sleep 10
done
exit 1
