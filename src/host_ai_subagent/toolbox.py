"""Stdio MCP children used by the developer subagent.

The operator names the servers. This process starts only the enabled ones,
passes a named environment allow-list, and returns short tool results to the
local model. The lead model never sees those results.
"""

import json
import os
import re
from contextlib import AsyncExitStack

import mcp_types
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from host_ai_subagent.checks import run_recipe
from host_ai_subagent.config import DeveloperSettings
from host_ai_subagent.workspace import Workspace

_EXPOSED = re.compile(r"[A-Za-z0-9_]{1,80}")
_LOCALE = ("LANG", "LC_ALL", "LC_CTYPE")
_RESULT_CHARS = 6_000
_SCHEMA_CHARS = 4_000
_MUTATING_TOOLS = {
    "write_file",
    "append_file",
    "edit_file",
    "create_directory",
    "create_directory_with_parents",
    "move_file",
    "delete_file",
    "remove_file",
    "remove_directory",
}


class ToolBoxError(Exception):
    def __init__(self, server: str):
        self.server = server
        super().__init__("tool_server_unavailable")


class Toolbox:
    def __init__(self, settings: DeveloperSettings):
        self.settings = settings
        self.schemas = []
        self.read_only_schemas = []
        self.read_only_names = set()
        self._read_only_exposed = set()
        self.unavailable = []
        self._sessions = {}
        self._stack = None

    async def __aenter__(self):
        self._stack = AsyncExitStack()
        await self._stack.__aenter__()
        try:
            for spec in self.settings.tools:
                if not spec.enabled:
                    continue
                try:
                    await self._connect(spec)
                except ToolBoxError:
                    if spec.required:
                        raise
                    self.unavailable.append(spec.name)
                except Exception:
                    if spec.required:
                        raise ToolBoxError(spec.name) from None
                    self.unavailable.append(spec.name)
            self.schemas = [*_builtin_schemas(self.settings), *self.schemas]
            if len(self.schemas) > 48:
                raise ToolBoxError("toolbox")
            self.read_only_names = {"workspace_read_lines"} | self._read_only_exposed
            self.read_only_schemas = [
                schema
                for schema in self.schemas
                if schema["function"]["name"] in self.read_only_names
            ]
            return self
        except Exception:
            await self._stack.aclose()
            self._stack = None
            raise

    async def __aexit__(self, exc_type, exc, traceback):
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
        return False

    async def invoke(self, name, raw):
        if name == "workspace_read_lines":
            return _read_lines(self.settings, raw)
        if name == "run_check":
            return await _run_check(self.settings, raw)
        pair = self._sessions.get(name)
        if pair is None:
            return {"ok": False, "text": "unknown_tool"}
        try:
            arguments = json.loads(raw)
        except ValueError:
            return {"ok": False, "text": "invalid_arguments"}
        if not isinstance(arguments, dict):
            return {"ok": False, "text": "invalid_arguments"}
        session, remote = pair
        try:
            result = await session.call_tool(remote, arguments=arguments)
        except Exception as exc:
            return {"ok": False, "text": f"tool_failed: {exc.__class__.__name__}"[:300]}
        text = _render(result)
        return {
            "ok": not bool(getattr(result, "is_error", False)),
            "text": text[:_RESULT_CHARS],
            "truncated": len(text) > _RESULT_CHARS,
        }

    async def _connect(self, spec):
        params = StdioServerParameters(
            command=spec.command,
            args=[
                arg.replace("{workspace}", str(self.settings.workspace))
                for arg in spec.args
            ],
            env=_environment(spec),
            cwd=self.settings.workspace,
        )
        reader, writer = await self._stack.enter_async_context(stdio_client(params))
        session = await self._stack.enter_async_context(
            ClientSession(
                reader,
                writer,
                read_timeout_seconds=self.settings.limits.timeout_seconds,
            )
        )
        await session.initialize()
        listed = []
        cursor = None
        for _ in range(8):
            page = await session.list_tools(
                params=mcp_types.PaginatedRequestParams(cursor=cursor) if cursor else None
            )
            listed.extend(page.tools)
            cursor = page.next_cursor
            if not cursor:
                break
        allow = set(spec.allow)
        added = 0
        for tool in listed:
            if allow and tool.name not in allow:
                continue
            exposed = f"{spec.name}_{tool.name}"
            if not _EXPOSED.fullmatch(exposed) or exposed in self._sessions:
                raise ToolBoxError(spec.name)
            self._sessions[exposed] = (session, tool.name)
            self.schemas.append(_schema(exposed, tool))
            if self._is_read_only(tool.name, tool):
                self._read_only_exposed.add(exposed)
            added += 1
        if added == 0 and spec.required:
            raise ToolBoxError(spec.name)
        if added == 0:
            self.unavailable.append(spec.name)

    def _is_read_only(self, remote, tool):
        annotations = getattr(tool, "annotations", None)
        return (
            remote not in _MUTATING_TOOLS
            and getattr(annotations, "read_only_hint", None) is True
        )


def _environment(spec):
    env = {key: os.environ[key] for key in _LOCALE if os.environ.get(key)}
    for key in spec.env_pass:
        value = os.environ.get(key)
        if not value:
            raise ToolBoxError(spec.name)
        env[key] = value
    proxy = _registry_proxy(spec)
    if proxy is not None:
        env["npm_config_proxy"] = proxy
        env["npm_config_https_proxy"] = proxy
    return env or None


def _registry_proxy(spec):
    if os.path.basename(spec.command) not in {"npm", "npx"}:
        return None
    for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        value = os.environ.get(key)
        if value:
            return value
    return "null"


def _builtin_schemas(settings):
    schemas = [
        {
            "type": "function",
            "function": {
                "name": "workspace_read_lines",
                "description": "Прочитай диапазон строк с номерами. Нумерация с единицы. Для чтения файлов используй только этот инструмент.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "from_line": {"type": "integer", "minimum": 1},
                        "lines": {"type": "integer", "minimum": 1, "maximum": 120},
                    },
                    "required": ["path"],
                    "additionalProperties": False,
                },
            },
        }
    ]
    if settings.checks.recipes:
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": "run_check",
                    "description": "Запусти заранее описанную проверку. Допустимые recipe_id: "
                    + ", ".join(recipe.id for recipe in settings.checks.recipes)
                    + ".",
                    "parameters": {
                        "type": "object",
                        "properties": {"recipe_id": {"type": "string"}},
                        "required": ["recipe_id"],
                        "additionalProperties": False,
                    },
                },
            }
        )
    return schemas


def _read_lines(settings, raw):
    result = Workspace(settings.workspace).invoke("read_lines", raw)
    if "error" in result:
        return {"ok": False, "text": result["error"]}
    start = result["source"]["from_line"]
    numbered = [
        f"{start + index}|{line}" for index, line in enumerate(result["lines"])
    ]
    return {"ok": True, "source": result["source"], "text": "\n".join(numbered)}


async def _run_check(settings, raw):
    try:
        arguments = json.loads(raw)
    except ValueError:
        return {"ok": False, "text": "invalid_arguments"}
    recipe_id = arguments.get("recipe_id") if isinstance(arguments, dict) else None
    if not isinstance(recipe_id, str):
        return {"ok": False, "text": "invalid_arguments"}
    return await run_recipe(settings, recipe_id)


def _schema(name, tool):
    raw = tool.input_schema if isinstance(tool.input_schema, dict) else {}
    if raw.get("type") != "object" or len(json.dumps(raw)) > _SCHEMA_CHARS:
        raw = {"type": "object", "additionalProperties": True}
    description = (tool.description or tool.name).strip()
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description[:300],
            "parameters": raw,
        },
    }


def _render(result):
    parts = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parts.append(text)
        else:
            parts.append("[non-text]")
    if not parts and getattr(result, "structured_content", None) is not None:
        parts.append(
            json.dumps(result.structured_content, ensure_ascii=False, default=str)
        )
    return "\n".join(parts)
