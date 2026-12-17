import asyncio
from pathlib import Path

from host_ai_subagent.checks import _argv, run_recipe
from host_ai_subagent.config import Checks, DeveloperSettings, LlamaSettings, Recipe, ToolServer


def _settings(tmp_path, recipes, runtime="process", image=""):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return DeveloperSettings(
        workspace=workspace,
        llama=LlamaSettings(
            base_url="http://127.0.0.1:9",
            context_tokens=4096,
            max_tokens=512,
            reasoning_budget_tokens=128,
        ),
        tools=[ToolServer(name="files", command="python3")],
        checks=Checks(runtime=runtime, image=image, recipes=recipes),
    )


def test_recipes_keep_real_exit_codes_and_timeout(tmp_path):
    settings = _settings(
        tmp_path,
        [
            Recipe(id="pass", argv=["python3", "-c", "print('ok')"], timeout_seconds=5),
            Recipe(id="fail", argv=["python3", "-c", "raise SystemExit(3)"], timeout_seconds=5),
            Recipe(
                id="hang",
                argv=["python3", "-c", "import time; time.sleep(30)"],
                timeout_seconds=1,
            ),
        ],
    )
    passed, failed, hung = asyncio.run(_run(settings))
    assert passed["returncode"] == 0 and passed["ok"]
    assert failed["returncode"] == 3 and not failed["ok"]
    assert hung["reason"] == "timeout" and hung["returncode"] is None


def test_docker_recipe_does_not_inherit_arguments(tmp_path):
    settings = _settings(
        tmp_path,
        [Recipe(id="pytest", argv=["python3", "-m", "pytest", "-q"])],
        runtime="docker",
        image="python:3.12-slim",
    )
    argv = _argv(settings, settings.checks.recipes[0])
    assert argv[:6] == ["docker", "run", "--rm", "--network", "none", "--security-opt"]
    assert "no-new-privileges" in argv
    assert settings.checks.image in argv
    assert argv[-4:] == ["python3", "-m", "pytest", "-q"]
    assert "--privileged" not in argv


async def _run(settings):
    return [
        await run_recipe(settings, "pass"),
        await run_recipe(settings, "fail"),
        await run_recipe(settings, "hang"),
    ]
