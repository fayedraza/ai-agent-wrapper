"""Unit tests for the pluggable LLM provider layer (Gemini, Claude, OpenAI-compatible)."""

from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel

from brain.claude_model import ResolvedModel, model_rejection_message
from brain.meta_planner.estimate import prices_for
from brain.meta_planner.models import AgentSpec
from engine.agent_call import AgentQuestion, call_agent
from llm.errors import (
    LLMAuthError,
    LLMNotFoundError,
    LLMPromptTooLongError,
    LLMThinkingUnsupportedError,
)
from llm.gemini_provider import (
    GeminiAsyncClient,
    GeminiProvider,
    GeminiSyncClient,
    _to_gemini_contents,
    _to_gemini_tools,
)
from llm.openai_provider import (
    OpenAIAsyncClient,
    OpenAISyncClient,
    _to_openai_messages,
    _to_openai_tools,
)
from llm.registry import active_provider_id, get_provider, providers_status, resolve_active_model
from projects.app_settings import AppSettings


class _SampleOut(BaseModel):
    answer: str
    count: int


# ---- Registry & resolution -------------------------------------------------


def test_active_provider_precedence() -> None:
    # 1. Explicit app setting beats env var and keys.
    s = AppSettings(llm_provider="gemini")
    assert active_provider_id(s, {"LLM_PROVIDER": "openai", "ANTHROPIC_API_KEY": "sk-ant"}) == "gemini"

    # 2. LLM_PROVIDER env var beats auto-detection.
    assert active_provider_id(AppSettings(), {"LLM_PROVIDER": "ollama", "ANTHROPIC_API_KEY": "sk-ant"}) == "ollama"

    # 3. Auto-detect picks configured key.
    assert active_provider_id(AppSettings(), {"GEMINI_API_KEY": "AIza-test"}) == "gemini"
    assert active_provider_id(AppSettings(), {"GOOGLE_API_KEY": "AIza-test"}) == "gemini"
    assert active_provider_id(AppSettings(), {"OPENAI_API_KEY": "sk-test"}) == "openai"
    assert active_provider_id(AppSettings(), {"OPENROUTER_API_KEY": "sk-or-test"}) == "openrouter"
    assert active_provider_id(AppSettings(), {"ANTHROPIC_API_KEY": "sk-ant", "GEMINI_API_KEY": "AIza"}) == "anthropic"

    # 4. Fallback when nothing configured is anthropic (backward compatibility).
    assert active_provider_id(AppSettings(), {}) == "anthropic"


def test_resolve_active_model_for_gemini_and_ollama(tmp_path: Path) -> None:
    resolved = resolve_active_model(
        tmp_path / ".claude",
        settings=AppSettings(llm_provider="gemini", llm_model="gemini-2.5-flash"),
        env={"GEMINI_API_KEY": "k"},
    )
    assert resolved.provider == "gemini"
    assert resolved.model == "gemini-2.5-flash"

    default_gemini = resolve_active_model(
        tmp_path / ".claude",
        settings=AppSettings(llm_provider="gemini"),
        env={"GEMINI_API_KEY": "k"},
    )
    assert default_gemini.provider == "gemini"
    assert default_gemini.model == "gemini-2.5-pro"

    ollama = resolve_active_model(
        tmp_path / ".claude",
        settings=AppSettings(llm_provider="ollama"),
        env={},
    )
    assert ollama.provider == "ollama"
    assert ollama.model == "qwen3:32b"


def test_providers_status_reports_configured_without_leaking_keys(tmp_path: Path) -> None:
    status = providers_status(
        tmp_path / ".claude",
        settings=AppSettings(llm_provider="gemini"),
        env={"GEMINI_API_KEY": "secret-gemini-key"},
    )
    assert status.active_provider == "gemini"
    assert status.active_model == "gemini-2.5-pro"
    by_id = {p.id: p for p in status.providers}
    assert by_id["gemini"].configured is True
    assert by_id["anthropic"].configured is False
    assert by_id["ollama"].configured is True
    assert "secret-gemini-key" not in status.model_dump_json()


# ---- Pricing ---------------------------------------------------------------


def test_prices_for_multi_provider_models() -> None:
    assert prices_for("gemini-2.5-pro") == (1.25, 10.0)
    assert prices_for("google/gemini-2.5-flash") == (0.30, 2.50)
    assert prices_for("models/gemini-2.5-flash-lite") == (0.10, 0.40)
    assert prices_for("gpt-5") == (1.25, 10.0)
    assert prices_for("openai/gpt-5-mini") == (0.25, 2.0)
    assert prices_for("qwen3:32b") == (0.0, 0.0)
    assert prices_for("deepseek-r1:32b") == (0.0, 0.0)
    # Existing Claude Bedrock suffix still resolves to Claude pricing, not $0.
    assert prices_for("us.anthropic.claude-sonnet-4-6-v1:0") == (3.0, 15.0)


# ---- Gemini adapter --------------------------------------------------------


def test_gemini_requires_api_key() -> None:
    client = GeminiSyncClient(api_key=None)
    with pytest.raises(LLMAuthError, match="GEMINI_API_KEY"):
        client.messages.parse(
            model="gemini-2.5-pro",
            max_tokens=1024,
            system="sys",
            messages=[{"role": "user", "content": "hi"}],
            output_format=_SampleOut,
        )


def test_gemini_message_and_tool_translation_preserves_thought_signature() -> None:
    raw_sig = b"\x01\x02sig-bytes"
    sig_b64 = base64.b64encode(raw_sig).decode("ascii")
    messages = [
        {"role": "user", "content": "Look up card 1"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "checking tool", "signature": sig_b64},
                {
                    "type": "tool_use",
                    "id": "call_1",
                    "name": "cards__get",
                    "input": {"id": 1},
                    "thought_signature": sig_b64,
                },
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": '{"name":"Pikachu"}'}],
        },
    ]
    contents = _to_gemini_contents(messages)
    assert [c.role for c in contents] == ["user", "model", "user"]
    model_parts = contents[1].parts
    assert model_parts[0].thought is True
    assert model_parts[0].thought_signature == raw_sig
    assert model_parts[1].function_call.name == "cards__get"
    assert model_parts[1].thought_signature == raw_sig
    fn_resp = contents[2].parts[0].function_response
    assert fn_resp.name == "cards__get"
    assert fn_resp.response == {"result": '{"name":"Pikachu"}'}

    tools = _to_gemini_tools(
        [
            {
                "name": "cards__get",
                "description": "Fetch card",
                "input_schema": {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object", "properties": {"id": {"type": "integer"}}},
            }
        ]
    )
    assert tools is not None
    decl = tools[0].function_declarations[0]
    assert decl.name == "cards__get"
    assert "$schema" not in decl.parameters_json_schema


def test_gemini_sync_parse_native_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls.append({"model": model, "config": config})
            if len(calls) == 1:
                raise ValueError("Unsupported schema feature")
            return SimpleNamespace(parsed=None, text='```json\n{"answer": "ok", "count": 3}\n```')

    monkeypatch.setattr("llm.gemini_provider.genai.Client", lambda **kw: SimpleNamespace(models=FakeModels()))
    client = GeminiSyncClient(api_key="test-key")
    res = client.messages.parse(
        model="gemini-2.5-pro",
        max_tokens=2048,
        system="sys",
        messages=[{"role": "user", "content": "hi"}],
        output_format=_SampleOut,
    )
    assert res.parsed_output == _SampleOut(answer="ok", count=3)
    assert len(calls) == 2


def test_gemini_streaming_through_call_agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw_sig = b"sig123"

    async def fake_stream(**kwargs):
        async def gen():
            yield SimpleNamespace(
                usage_metadata=SimpleNamespace(prompt_token_count=40, candidates_token_count=5, thoughts_token_count=10, cached_content_token_count=0),
                candidates=[
                    SimpleNamespace(
                        finish_reason=None,
                        content=SimpleNamespace(
                            parts=[SimpleNamespace(text="reasoning...", thought=True, thought_signature=raw_sig, function_call=None)]
                        ),
                    )
                ],
            )
            yield SimpleNamespace(
                usage_metadata=SimpleNamespace(prompt_token_count=40, candidates_token_count=12, thoughts_token_count=10, cached_content_token_count=0),
                candidates=[
                    SimpleNamespace(
                        finish_reason=genai_types.FinishReason.STOP,
                        content=SimpleNamespace(
                            parts=[SimpleNamespace(text="Hello from Gemini!", thought=False, thought_signature=None, function_call=None)]
                        ),
                    )
                ],
            )

        return gen()

    fake_aio = SimpleNamespace(models=SimpleNamespace(generate_content_stream=fake_stream))
    monkeypatch.setattr("llm.gemini_provider.genai.Client", lambda **kw: SimpleNamespace(aio=fake_aio))

    thoughts: list[str] = []
    agent = AgentSpec(node_id="a1", parent_id=None, task_type="research", responsibility="Say hello", depends_on=[], nodes=[])
    outcome = call_agent(
        make_client=lambda: GeminiAsyncClient(api_key="test-key"),
        model=ResolvedModel("gemini-2.5-pro", "App Settings (Google Gemini)", provider="gemini"),
        intent="Say hello",
        agent=agent,
        dependency_results={},
        project_root=tmp_path,
        on_thinking=thoughts.append,
    )
    assert outcome.text == "Hello from Gemini!"
    assert outcome.input_tokens == 40
    assert outcome.output_tokens == 22
    assert thoughts == ["reasoning..."]


def test_gemini_question_marker_pauses_stream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def fake_stream(**kwargs):
        async def gen():
            yield SimpleNamespace(
                usage_metadata=SimpleNamespace(prompt_token_count=20, candidates_token_count=5, thoughts_token_count=0, cached_content_token_count=0),
                candidates=[
                    SimpleNamespace(
                        finish_reason=genai_types.FinishReason.STOP,
                        content=SimpleNamespace(
                            parts=[SimpleNamespace(text="Context here.\n@@question: Which color?\n", thought=False, thought_signature=None, function_call=None)]
                        ),
                    )
                ],
            )

        return gen()

    fake_aio = SimpleNamespace(models=SimpleNamespace(generate_content_stream=fake_stream))
    monkeypatch.setattr("llm.gemini_provider.genai.Client", lambda **kw: SimpleNamespace(aio=fake_aio))

    agent = AgentSpec(node_id="a1", parent_id=None, task_type="plan", responsibility="Plan", depends_on=[], nodes=[])
    with pytest.raises(AgentQuestion) as exc:
        call_agent(
            make_client=lambda: GeminiAsyncClient(api_key="test-key"),
            model=ResolvedModel("gemini-2.5-pro", "App Settings (Google Gemini)", provider="gemini"),
            intent="Pick a color",
            agent=agent,
            dependency_results={},
            project_root=tmp_path,
        )
    assert exc.value.question == "Which color?"
    assert "Context here." in exc.value.text


def test_model_rejection_message_handles_gemini_not_found() -> None:
    msg = model_rejection_message(
        LLMNotFoundError("models/gemini-bad is not found"),
        ResolvedModel("gemini-bad", "App Settings (Google Gemini)", provider="gemini"),
    )
    assert msg is not None
    assert "Google Gemini rejected the model 'gemini-bad'" in msg


# ---- OpenAI-compatible adapter --------------------------------------------


def test_openai_message_and_tool_translation() -> None:
    messages = [
        {"role": "user", "content": "Check repo"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Checking..."},
                {"type": "tool_use", "id": "tc_1", "name": "git__status", "input": {"path": "."}},
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "tc_1", "content": "clean"}],
        },
    ]
    translated = _to_openai_messages("sys prompt", messages)
    assert translated[0] == {"role": "system", "content": "sys prompt"}
    assert translated[2]["tool_calls"][0]["function"]["name"] == "git__status"
    assert translated[3] == {"role": "tool", "tool_call_id": "tc_1", "content": "clean"}

    tools = _to_openai_tools([{"name": "git__status", "description": "Status", "input_schema": {"type": "object"}}])
    assert tools == [
        {"type": "function", "function": {"name": "git__status", "description": "Status", "parameters": {"type": "object"}}}
    ]


def test_openai_streaming_with_reasoning_through_call_agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class FakeStream:
        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            yield SimpleNamespace(
                usage=None,
                choices=[SimpleNamespace(finish_reason=None, delta=SimpleNamespace(content=None, reasoning_content="step 1", tool_calls=None))],
            )
            yield SimpleNamespace(
                usage=SimpleNamespace(prompt_tokens=30, completion_tokens=15),
                choices=[SimpleNamespace(finish_reason="stop", delta=SimpleNamespace(content="Done via OpenAI!", reasoning_content=None, tool_calls=None))],
            )

        async def close(self):
            pass

    class FakeAsyncOpenAI:
        def __init__(self, **_kw):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **_kw):
            return FakeStream()

        async def close(self):
            pass

    monkeypatch.setattr("llm.openai_provider.openai.AsyncOpenAI", FakeAsyncOpenAI)

    thoughts: list[str] = []
    agent = AgentSpec(node_id="a1", parent_id=None, task_type="build", responsibility="Build", depends_on=[], nodes=[])
    outcome = call_agent(
        make_client=lambda: OpenAIAsyncClient(
            provider_id="ollama",
            label="Ollama (Local)",
            env_var="OLLAMA_API_KEY",
            requires_api_key=False,
            api_key=None,
            base_url="http://localhost:11434/v1",
        ),
        model=ResolvedModel("qwen3:32b", "App Settings (Ollama (Local))", provider="ollama"),
        intent="Build",
        agent=agent,
        dependency_results={},
        project_root=tmp_path,
        on_thinking=thoughts.append,
    )
    assert outcome.text == "Done via OpenAI!"
    assert outcome.input_tokens == 30
    assert outcome.output_tokens == 15
    assert thoughts == ["step 1"]


def test_openai_sync_parse_falls_back_to_json_object(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeCompletions:
        def parse(self, **_kw):
            raise RuntimeError("json_schema not supported")

        def create(self, **_kw):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"answer":"fallback","count":7}'))]
            )

    monkeypatch.setattr(
        "llm.openai_provider.openai.OpenAI",
        lambda **_kw: SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())),
    )
    client = OpenAISyncClient(
        provider_id="openrouter",
        label="OpenRouter",
        env_var="OPENROUTER_API_KEY",
        requires_api_key=True,
        api_key="or-key",
        base_url="https://openrouter.ai/api/v1",
    )
    res = client.messages.parse(
        model="google/gemini-2.5-pro",
        max_tokens=1024,
        system="sys",
        messages=[{"role": "user", "content": "hi"}],
        output_format=_SampleOut,
    )
    assert res.parsed_output == _SampleOut(answer="fallback", count=7)


# ---- Gateway API -----------------------------------------------------------


def test_gateway_providers_and_app_settings(client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    resp = client.get("/api/llm/providers")
    assert resp.status_code == 200
    data = resp.json()
    assert data["active_provider"] == "gemini"
    assert data["active_model"] == "gemini-2.5-pro"

    put = client.put(
        "/api/app-settings",
        json={"llm_provider": "gemini", "llm_model": "gemini-2.5-flash"},
    )
    assert put.status_code == 200
    assert put.json()["llm_provider"] == "gemini"
    assert put.json()["llm_model"] == "gemini-2.5-flash"

    resp2 = client.get("/api/llm/providers")
    assert resp2.status_code == 200
    assert resp2.json()["active_model"] == "gemini-2.5-flash"

    bad = client.put("/api/app-settings", json={"llm_provider": "not-a-provider"})
    assert bad.status_code == 422


def test_gateway_key_store_endpoints_and_permissions(client) -> None:
    import stat

    from llm import key_store

    save = client.put("/api/llm/providers/gemini/key", json={"api_key": "AIzaSy-secret-key-9876"})
    assert save.status_code == 200
    body = save.json()
    by_id = {p["id"]: p for p in body["providers"]}
    assert by_id["gemini"]["configured"] is True
    assert by_id["gemini"]["key_source"] == "ui"
    assert by_id["gemini"]["key_hint"] == "••••9876"
    # The full key must never appear in the API response.
    assert "AIzaSy-secret-key-9876" not in save.text

    # Stored file must be owner-only (0600).
    mode = stat.S_IMODE(key_store.keys_path().stat().st_mode)
    assert mode == 0o600

    # Removing the key clears UI storage.
    removed = client.delete("/api/llm/providers/gemini/key")
    assert removed.status_code == 200
    by_id2 = {p["id"]: p for p in removed.json()["providers"]}
    assert by_id2["gemini"]["key_source"] == "none"
    assert by_id2["gemini"]["configured"] is False


def test_gateway_test_connection_endpoint(client, monkeypatch: pytest.MonkeyPatch) -> None:
    provider = get_provider("gemini")
    called: list[dict[str, Any]] = []

    def fake_ping(*, model, base_url=None, api_key=None, env=None):
        called.append({"model": model, "api_key": api_key})

    monkeypatch.setattr(provider, "ping", fake_ping)
    resp = client.post(
        "/api/llm/providers/test",
        json={"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "AIza-inline"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["model"] == "gemini-2.5-flash"
    assert data["latency_ms"] >= 1
    assert called == [{"model": "gemini-2.5-flash", "api_key": "AIza-inline"}]

    def fail_ping(**_kw):
        raise LLMAuthError("Bad API key")

    monkeypatch.setattr(provider, "ping", fail_ping)
    resp_err = client.post("/api/llm/providers/test", json={"provider": "gemini", "model": "gemini-2.5-flash"})
    assert resp_err.status_code == 200
    assert resp_err.json()["ok"] is False
    assert "Bad API key" in resp_err.json()["message"]


def test_gateway_per_agent_model_overrides_update_estimates(client, fake_redis, tmp_path: Path) -> None:
    from brain.meta_planner.estimate import estimate_plan
    from brain.meta_planner.models import DagBlueprint
    from engine.plan_store import save_plan
    from tests.conftest import choose_project

    choose_project(tmp_path)
    bp = estimate_plan(
        DagBlueprint(
            intent="Build feature",
            agents=[
                AgentSpec(node_id="researcher", parent_id=None, task_type="research", responsibility="Research", depends_on=[], nodes=[]),
                AgentSpec(node_id="builder", parent_id="researcher", task_type="build", responsibility="Build", depends_on=["researcher"], nodes=[]),
            ],
        ),
        tmp_path,
        model="gemini-2.5-pro",
    )
    plan_id = save_plan(fake_redis, bp, project_root=tmp_path)
    pro_research_cost = bp.agents[0].estimated_cost_usd
    pro_total_cost = bp.aggregate_estimated_cost_usd

    # Switch researcher to gemini-2.5-flash (cheaper) and builder to local Ollama ($0).
    resp = client.put(
        f"/api/plans/{plan_id}/models",
        json={
            "agents": {
                "researcher": {"llm_provider": "gemini", "llm_model": "gemini-2.5-flash"},
                "builder": {"llm_provider": "ollama", "llm_model": "qwen3:32b"},
            }
        },
    )
    assert resp.status_code == 200
    updated = resp.json()
    by_id = {a["node_id"]: a for a in updated["agents"]}
    assert by_id["researcher"]["llm_provider"] == "gemini"
    assert by_id["researcher"]["llm_model"] == "gemini-2.5-flash"
    assert by_id["researcher"]["estimated_cost_usd"] < pro_research_cost
    assert by_id["builder"]["llm_provider"] == "ollama"
    assert by_id["builder"]["llm_model"] == "qwen3:32b"
    assert by_id["builder"]["estimated_cost_usd"] == 0.0
    assert updated["aggregate_estimated_cost_usd"] < pro_total_cost

    # Unknown agent is rejected cleanly.
    bad = client.put(f"/api/plans/{plan_id}/models", json={"agents": {"ghost": {"llm_model": "gemini-2.5-flash"}}})
    assert bad.status_code == 400


def test_gemini_retries_transient_503_before_succeeding(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise genai_errors.ServerError(
                    503,
                    {"error": {"code": 503, "message": "High demand", "status": "UNAVAILABLE"}},
                    None,
                )
            return SimpleNamespace(parsed=_SampleOut(answer="recovered", count=1), text=None)

    monkeypatch.setattr("llm.gemini_provider._TRANSIENT_BACKOFF_SECONDS", (0.0, 0.0))
    monkeypatch.setattr("llm.gemini_provider.genai.Client", lambda **kw: SimpleNamespace(models=FakeModels()))

    client = GeminiSyncClient(api_key="test-key")
    res = client.messages.parse(
        model="gemini-3.8-flash",
        max_tokens=1024,
        system="sys",
        messages=[{"role": "user", "content": "hi"}],
        output_format=_SampleOut,
    )
    assert attempts == 2
    assert res.parsed_output == _SampleOut(answer="recovered", count=1)


def test_create_run_uses_active_gemini_model_not_claude_default(client, fake_redis, tmp_path: Path) -> None:
    from langgraph.checkpoint.memory import InMemorySaver

    from brain.meta_planner.estimate import estimate_plan
    from brain.meta_planner.models import DagBlueprint
    from engine.plan_store import save_plan
    from gateway.main import app, get_agent_client, get_checkpointer, get_run_launcher
    from tests.conftest import choose_project
    from tests.engine.conftest import FakeAgentClient, agent_client_factory

    choose_project(tmp_path)
    assert client.put(
        "/api/app-settings",
        json={"llm_provider": "gemini", "llm_model": "gemini-3.8-flash"},
    ).status_code == 200

    bp = estimate_plan(
        DagBlueprint(
            intent="Test run",
            agents=[AgentSpec(node_id="a1", parent_id=None, task_type="research", responsibility="Check", depends_on=[], nodes=[])],
        ),
        tmp_path,
        model="gemini-3.8-flash",
    )
    plan_id = save_plan(fake_redis, bp, project_root=tmp_path)

    fake_client = FakeAgentClient()
    app.dependency_overrides[get_agent_client] = lambda: agent_client_factory(fake_client)
    app.dependency_overrides[get_checkpointer] = lambda: InMemorySaver()
    app.dependency_overrides[get_run_launcher] = lambda: (lambda task: task())
    try:
        resp = client.post("/api/runs", json={"plan_id": plan_id, "decisions": []})
        assert resp.status_code == 200
        run_id = resp.json()["run_id"]
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["model"] == "gemini-3.8-flash"
        assert fake_client.calls[0]["model"] == "gemini-3.8-flash"
    finally:
        app.dependency_overrides.pop(get_agent_client, None)
        app.dependency_overrides.pop(get_checkpointer, None)
        app.dependency_overrides.pop(get_run_launcher, None)



