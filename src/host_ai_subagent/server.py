"""Expose the local harness as a stdio MCP server."""

import argparse
from pathlib import Path
from typing import Annotated, Literal

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from host_ai_subagent.config import Settings, load_settings
from host_ai_subagent.harness import Harness, Profile, Report
from host_ai_subagent.inference import InferenceError, Llama
from host_ai_subagent.workspace import Workspace


class Status(BaseModel):
    transport: Literal["stdio"] = "stdio"
    workspace_mode: Literal["read_only"] = "read_only"
    ready: bool
    model: str
    context_tokens: int
    reason: str | None = None


def create_server(settings: Settings) -> MCPServer:
    server = MCPServer("host_ai_subagent", version="0.1.0", log_level="WARNING")
    harness = Harness(settings, Workspace(settings.workspace))
    read_only = ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, openWorldHint=False
    )
    timeout = httpx.Timeout(settings.limits.timeout_seconds, connect=5)

    @server.tool(annotations=read_only)
    async def subagent_status() -> Status:
        """Check model alias and context window without generating a response."""
        reason = None
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            try:
                await Llama(settings.llama, client).check()
            except InferenceError as exc:
                reason = str(exc)
        return Status(
            ready=reason is None,
            reason=reason,
            model=settings.llama.model,
            context_tokens=settings.llama.context_tokens,
        )

    @server.tool(annotations=read_only)
    async def analyze_workspace(
        task: Annotated[str, Field(min_length=1, max_length=6000)],
        profile: Profile = "coding",
    ) -> Report:
        """Ask the local model to inspect relevant workspace files and return findings with source lines."""
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            return await harness.analyze(Llama(settings.llama, client), task, profile)

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    try:
        settings = load_settings(args.config)
        server = create_server(settings)
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("Cannot load configuration. Check workspace, llama and limits.")
    server.run(transport="stdio")
