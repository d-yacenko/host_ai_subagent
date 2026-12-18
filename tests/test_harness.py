import asyncio
import json

import httpx
import pytest

from host_ai_subagent.config import Limits, LlamaSettings, Settings
from host_ai_subagent.harness import Harness
from host_ai_subagent.inference import Llama
from host_ai_subagent.workspace import Workspace


def test_reserves_final_turn_and_preserves_reasoning(tmp_path):
    (tmp_path / "app.py").write_text("VALUE = 7\n", encoding="utf-8")
    settings = Settings(workspace=tmp_path, limits=Limits(max_turns=2))
    completions = []

    def respond(request):
        if request.url.path == "/props":
            return httpx.Response(
                200,
                json={
                    "model_alias": settings.llama.model,
                    "default_generation_settings": {
                        "n_ctx": settings.llama.context_tokens
                    },
                },
            )
        body = json.loads(request.content)
        assert body["reasoning_effort"] == "high"
        assert body["cache_prompt"] is True
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"input_tokens": 70})
        completions.append(body)
        if len(completions) == 1:
            assert body["tool_choice"] == "auto"
            message = {
                "reasoning_content": "internal trace",
                "tool_calls": [
                    {
                        "id": "read_app",
                        "function": {
                            "name": "read_lines",
                            "arguments": '{"path":"app.py"}',
                        },
                    },
                ],
            }
            finish = "tool_calls"
        else:
            assert body["tool_choice"] == "none"
            assert "tools" not in body
            assert body["messages"][-3]["reasoning_content"] == "internal trace"
            assert "VALUE = 7" in body["messages"][-2]["content"]
            message = {"content": "<think>hidden</think>app.py:1 sets the value."}
            finish = "stop"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens_details": {"cached_tokens": 30}},
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await Harness(settings, Workspace(tmp_path)).analyze(
                Llama(settings.llama, client), "Audit.", "coding"
            )

    report = asyncio.run(run())
    assert report.status == "completed"
    assert report.summary == "app.py:1 sets the value."
    assert report.evidence[0].path == "app.py"
    assert report.metrics.tool_calls == 1
    assert report.metrics.input_tokens == 140
    assert report.metrics.cached_input_tokens == 60


def test_reasoning_off_explicitly_disables_template_thinking():
    settings = LlamaSettings(
        reasoning_effort="off", reasoning_budget_tokens=0, max_tokens=512
    )
    body = Llama(settings, None)._body([{"role": "user", "content": "x"}], [])
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "reasoning_effort" not in body
    assert "reasoning_budget_tokens" not in body


def test_checks_context_before_sending_generation(tmp_path):
    settings = Settings(
        workspace=tmp_path,
        llama=LlamaSettings(
            context_tokens=4096,
            max_tokens=1024,
            reasoning_budget_tokens=512,
        ),
    )

    class NoRoom:
        async def check(self):
            pass

        async def count(self, messages, tools):
            return 3073

        async def complete(self, messages, tools):
            pytest.fail("A context overflow must not reach generation")

    report = asyncio.run(
        Harness(settings, Workspace(tmp_path)).analyze(NoRoom(), "Audit.", "data")
    )
    assert report.status == "partial"
    assert report.reason == "context_limit"
    assert report.metrics.turns == 0


@pytest.mark.parametrize(
    ("content", "finish", "reason"),
    [
        ("Partial finding.", "length", "generation_limit"),
        ("x" * 8001, "stop", "summary_limit"),
    ],
)
def test_truncated_summary_is_reported_as_partial(tmp_path, content, finish, reason):
    settings = Settings(workspace=tmp_path)

    class Truncated:
        async def check(self):
            pass

        async def count(self, messages, tools):
            return 500

        async def complete(self, messages, tools):
            return {"content": content}, finish, None

    report = asyncio.run(
        Harness(settings, Workspace(tmp_path)).analyze(Truncated(), "Audit.", "coding")
    )
    assert report.status == "partial"
    assert report.reason == reason
    assert report.summary == content[:8000]
