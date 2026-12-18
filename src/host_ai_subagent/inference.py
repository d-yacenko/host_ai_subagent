"""Provider adapter for a local llama-server with exact input token counting."""

import json

import httpx

from host_ai_subagent.config import LlamaSettings


class InferenceError(Exception):
    pass


class Llama:
    def __init__(self, settings: LlamaSettings, client: httpx.AsyncClient):
        self.settings = settings
        self.client = client

    def _headers(self):
        path = self.settings.api_key_file
        if path is None:
            return None
        text = path.expanduser().read_text(encoding="utf-8").strip()
        if text.startswith("{"):
            value = json.loads(text).get("api_key")
            if not isinstance(value, str) or not value.strip():
                raise InferenceError("inference_unavailable")
            text = value.strip()
        if not text:
            raise InferenceError("inference_unavailable")
        return {"Authorization": f"Bearer {text}"}

    async def _json(self, method, path, *, timeout=None, **options):
        request_options = dict(options)
        if timeout is not None:
            request_options["timeout"] = timeout
        headers = self._headers()
        if headers is not None:
            request_options["headers"] = headers
        try:
            response = await self.client.request(
                method, self.settings.base_url.rstrip("/") + path, **request_options
            )
            response.raise_for_status()
            value = response.json()
        except (httpx.HTTPError, ValueError):
            raise InferenceError("inference_unavailable") from None
        if not isinstance(value, dict):
            raise InferenceError("invalid_model_response")
        return value

    async def check(self):
        value = await self._json("GET", "/props", timeout=4)
        generation = value.get("default_generation_settings")
        if (
            value.get("model_alias") != self.settings.model
            or not isinstance(generation, dict)
            or generation.get("n_ctx") != self.settings.context_tokens
        ):
            raise InferenceError("model_or_context_mismatch")

    async def slot_busy(self):
        try:
            response = await self.client.get(
                self.settings.base_url.rstrip("/") + "/slots",
                timeout=4,
                headers=self._headers(),
            )
            response.raise_for_status()
            value = response.json()
        except (httpx.HTTPError, ValueError):
            raise InferenceError("inference_unavailable") from None
        if not isinstance(value, list):
            raise InferenceError("invalid_model_response")
        return any(
            isinstance(slot, dict) and slot.get("is_processing") is True for slot in value
        )

    def _body(self, messages, tools):
        settings = self.settings
        body = {
            "model": settings.model,
            "messages": messages,
            "cache_prompt": settings.cache_prompt,
            "temperature": settings.temperature,
            "top_p": settings.top_p,
            "top_k": settings.top_k,
            "min_p": settings.min_p,
            "seed": settings.seed,
            "parallel_tool_calls": False,
            "tool_choice": "auto" if tools else "none",
        }
        if settings.reasoning_effort != "off":
            body["chat_template_kwargs"] = {
                "enable_thinking": True,
                "preserve_thinking": settings.preserve_thinking,
            }
            body["reasoning_effort"] = settings.reasoning_effort
            body["reasoning_format"] = "deepseek"
            body["reasoning_budget_tokens"] = settings.reasoning_budget_tokens
        else:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        if tools:
            body["tools"] = tools
        return body

    async def count(self, messages, tools):
        value = await self._json(
            "POST",
            "/v1/chat/completions/input_tokens",
            json=self._body(messages, tools),
        )
        tokens = value.get("input_tokens")
        if type(tokens) is not int or tokens < 1:
            raise InferenceError("token_count_unavailable")
        return tokens

    async def complete(self, messages, tools):
        body = self._body(messages, tools)
        value = await self._json(
            "POST",
            "/v1/chat/completions",
            json={
                **body,
                "max_tokens": self.settings.max_tokens,
                "stream": False,
            },
        )
        try:
            choice = value["choices"][0]
            message = choice["message"]
            if not isinstance(message, dict):
                raise TypeError
            usage = value.get("usage")
            details = (
                usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
            )
            cached = details.get("cached_tokens") if isinstance(details, dict) else None
            return (
                message,
                choice["finish_reason"],
                cached if type(cached) is int and cached >= 0 else None,
            )
        except (AttributeError, IndexError, KeyError, TypeError):
            raise InferenceError("invalid_model_response") from None
