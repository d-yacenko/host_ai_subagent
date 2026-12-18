"""Operator-owned configuration for the workspace and local inference."""

import re
import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

_SERVER_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
_COMMAND = re.compile(r"[A-Za-z0-9_./+-]{1,256}")
_TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
_IMAGE = re.compile(r"[A-Za-z0-9_./:-]{1,128}")

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LlamaSettings(SettingsModel):
    base_url: str = "http://127.0.0.1:18080"
    api_key_file: Path | None = None
    model: str = Field(default="Qwen4-35B-A3B", min_length=1, max_length=128)
    context_tokens: int = Field(default=65_536, ge=2048)
    max_tokens: int = Field(default=4096, ge=64, le=8192)
    reasoning_effort: Literal["off", "low", "high", "xhigh"] = "high"
    reasoning_budget_tokens: int = Field(default=3200, ge=0)
    preserve_thinking: bool = True
    cache_prompt: bool = True
    temperature: float = Field(default=1.0, ge=0, le=2)
    top_p: float = Field(default=0.95, gt=0, le=1)
    top_k: int = Field(default=20, ge=0)
    min_p: float = Field(default=0.0, ge=0, le=1)
    seed: int = 7

    @model_validator(mode="after")
    def check_runtime(self):
        parts = urlsplit(self.base_url)
        if (
            parts.scheme != "http"
            or parts.hostname not in {"127.0.0.1", "::1"}
            or parts.username is not None
            or parts.password is not None
            or parts.path not in {"", "/"}
            or parts.query
            or parts.fragment
        ):
            raise ValueError("base_url must be a loopback HTTP address")
        if parts.port is None or parts.port < 1:
            raise ValueError("base_url must include a port")
        if (
            self.reasoning_budget_tokens > self.max_tokens
            or self.max_tokens >= self.context_tokens
        ):
            raise ValueError("reasoning, output and context budgets must fit")
        if self.reasoning_effort == "off" and self.reasoning_budget_tokens != 0:
            raise ValueError("use zero reasoning budget with reasoning_effort = off")
        if self.api_key_file is not None and not self.api_key_file.expanduser().is_file():
            raise ValueError("api_key_file must exist")
        return self


class Limits(SettingsModel):
    timeout_seconds: int = Field(default=150, ge=5, le=600)
    max_turns: int = Field(default=6, ge=2, le=30)
    max_tool_calls: int = Field(default=10, ge=1, le=60)


class Settings(SettingsModel):
    workspace: Path
    llama: LlamaSettings = Field(default_factory=LlamaSettings)
    limits: Limits = Field(default_factory=Limits)


class ToolServer(SettingsModel):
    name: str
    command: str
    args: list[str] = Field(default_factory=list, max_length=24)
    enabled: bool = True
    required: bool = False
    allow: list[str] = Field(default_factory=list, max_length=64)
    env_pass: list[str] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def check_process(self):
        if not _SERVER_NAME.fullmatch(self.name):
            raise ValueError("tool server name must be a short identifier")
        if (
            not _COMMAND.fullmatch(self.command)
            or self.command.startswith("-")
            or ".." in self.command.split("/")
        ):
            raise ValueError("tool command must be one executable name or path")
        if any(not arg or "\x00" in arg or len(arg) > 512 for arg in self.args):
            raise ValueError("tool arguments must be short text")
        if len(set(self.allow)) != len(self.allow) or any(
            not _TOOL_NAME.fullmatch(name) for name in self.allow
        ):
            raise ValueError("tool allow list must contain unique tool names")
        if any(not _ENV_NAME.fullmatch(name) for name in self.env_pass):
            raise ValueError("env_pass must list environment variable names")
        return self


class Recipe(SettingsModel):
    id: str
    argv: list[str] = Field(min_length=1, max_length=12)
    timeout_seconds: int = Field(default=30, ge=1, le=120)
    output_chars: int = Field(default=4000, ge=200, le=4000)

    @model_validator(mode="after")
    def check_recipe(self):
        if not _SERVER_NAME.fullmatch(self.id):
            raise ValueError("recipe id must be a short identifier")
        if any(not arg or "\x00" in arg or len(arg) > 200 for arg in self.argv):
            raise ValueError("recipe arguments must be short text")
        if not _COMMAND.fullmatch(self.argv[0]) or ".." in self.argv[0].split("/"):
            raise ValueError("recipe command must be one executable name or path")
        return self


class Checks(SettingsModel):
    runtime: Literal["process", "docker"] = "process"
    image: str = ""
    recipes: list[Recipe] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def check_runtime(self):
        if self.runtime == "docker" and not _IMAGE.fullmatch(self.image):
            raise ValueError("docker runtime needs an image name")
        ids = [recipe.id for recipe in self.recipes]
        if len(ids) != len(set(ids)):
            raise ValueError("recipe ids must be unique")
        return self


class WakeSettings(SettingsModel):
    command: str
    args: list[str] = Field(default_factory=list, max_length=24)
    timeout_seconds: int = Field(default=2400, ge=5, le=3600)

    @model_validator(mode="after")
    def check_command(self):
        if (
            not _COMMAND.fullmatch(self.command)
            or self.command.startswith("-")
            or ".." in self.command.split("/")
        ):
            raise ValueError("wake command must be one executable name or path")
        if any(not arg or "\x00" in arg or len(arg) > 512 for arg in self.args):
            raise ValueError("wake arguments must be short text")
        return self


class DeveloperSettings(Settings):
    tools: list[ToolServer] = Field(min_length=1, max_length=12)
    state_dir: Path | None = None
    checks: Checks = Field(default_factory=Checks)
    wake: WakeSettings | None = None

    @model_validator(mode="after")
    def check_tools(self):
        names = [tool.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("tool server names must be unique")
        if not any(tool.enabled for tool in self.tools):
            raise ValueError("enable at least one tool server")
        return self


def _read_config(path: Path, workspace: Path | None = None):
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if workspace is None:
        data["workspace"] = (path.absolute().parent / data["workspace"]).resolve(
            strict=True
        )
    else:
        data["workspace"] = workspace.expanduser().resolve(strict=True)
        if data["workspace"] == Path(data["workspace"].anchor):
            raise ValueError("workspace must be a project directory")
    if not data["workspace"].is_dir():
        raise ValueError("workspace must be a directory")
    if data.get("state_dir"):
        state = (path.absolute().parent / data["state_dir"]).resolve()
        state.mkdir(parents=True, exist_ok=True)
        if not state.is_dir():
            raise ValueError("state_dir must be a directory")
        data["state_dir"] = state
    return data


def load_settings(path: Path) -> Settings:
    return Settings.model_validate(_read_config(path))


def load_developer_settings(
    path: Path, workspace: Path | None = None
) -> DeveloperSettings:
    return DeveloperSettings.model_validate(_read_config(path, workspace))
