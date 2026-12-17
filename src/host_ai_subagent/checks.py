"""Operator recipes. The model may choose a recipe id and nothing else."""

import asyncio
import os
import time

from host_ai_subagent.config import DeveloperSettings


async def run_recipe(settings: DeveloperSettings, recipe_id: str):
    recipe = next(
        (item for item in settings.checks.recipes if item.id == recipe_id), None
    )
    if recipe is None:
        return {"ok": False, "text": "unknown_recipe"}
    argv = _argv(settings, recipe)
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=None if settings.checks.runtime == "docker" else settings.workspace,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=_env(),
    )
    try:
        output, _ = await asyncio.wait_for(
            process.communicate(), recipe.timeout_seconds
        )
    except TimeoutError:
        process.kill()
        await process.wait()
        return {
            "ok": False,
            "recipe": recipe.id,
            "reason": "timeout",
            "returncode": None,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "output": "",
        }
    text = output.decode("utf-8", "replace")
    return {
        "ok": process.returncode == 0,
        "recipe": recipe.id,
        "returncode": process.returncode,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
        "output": text[-recipe.output_chars :],
    }


def _argv(settings, recipe):
    if settings.checks.runtime != "docker":
        return list(recipe.argv)
    workspace = settings.workspace
    return [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--security-opt",
        "no-new-privileges",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{workspace}:/work",
        "-w",
        "/work",
        settings.checks.image,
        *recipe.argv,
    ]


def _env():
    env = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "HOME": "/tmp"}
    return env
