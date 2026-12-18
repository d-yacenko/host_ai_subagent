#!/usr/bin/env bash
# Ensure the Colab Gemma server is running through the local keepalive daemon.
set -euo pipefail

health="http://127.0.0.1:18081/health"
control="http://127.0.0.1:18090"

http_code() {
  curl -sS -m 5 -o /dev/null -w '%{http_code}' "$health" 2>/dev/null || true
}

code=$(http_code)
if [[ "$code" == "200" ]]; then
  exit 0
fi

if [[ "$code" != "503" ]]; then
  if ! curl -sS -m 5 -o /dev/null -X POST "$control/restart" 2>/dev/null; then
    systemctl --user start colab-agent.service >/dev/null 2>&1 || true
    sleep 3
    curl -sS -m 5 -o /dev/null -X POST "$control/restart" 2>/dev/null || {
      echo "colab-agent daemon is not reachable on $control" >&2
      exit 1
    }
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
