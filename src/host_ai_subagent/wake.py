"""Start a configured runtime and wait until its own command says it is ready."""

import subprocess

from host_ai_subagent.config import WakeSettings


def ensure_awake(wake: WakeSettings | None) -> str | None:
    if wake is None:
        return None
    try:
        completed = subprocess.run(
            [wake.command, *wake.args],
            timeout=wake.timeout_seconds,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "wake_timeout"
    if completed.returncode != 0:
        return "wake_failed"
    return None
