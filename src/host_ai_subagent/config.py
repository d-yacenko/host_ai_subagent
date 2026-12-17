"""Operator-owned configuration for the workspace and local inference."""

import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LlamaSettings(SettingsModel):
    base_url: str = "http://127.0.0.1:18080"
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
        return self


class Limits(SettingsModel):
    timeout_seconds: int = Field(default=150, ge=5, le=600)
    max_turns: int = Field(default=6, ge=2, le=30)
    max_tool_calls: int = Field(default=10, ge=1, le=60)


class Settings(SettingsModel):
    workspace: Path
    llama: LlamaSettings = Field(default_factory=LlamaSettings)
    limits: Limits = Field(default_factory=Limits)


def load_settings(path: Path) -> Settings:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    data["workspace"] = (path.absolute().parent / data["workspace"]).resolve(
        strict=True
    )
    if not data["workspace"].is_dir():
        raise ValueError("workspace must be a directory")
    return Settings.model_validate(data)
