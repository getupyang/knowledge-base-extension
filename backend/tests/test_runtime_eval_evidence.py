"""Offline evidence contracts for the replay endpoint and real provider adapters."""

import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("field", ["expect_prompt_sha256", "expect_system_prompt_sha256"])
def test_frozen_replay_rejects_changed_input_before_provider(hermetic, monkeypatch, field):
    import eval_replay as replay

    monkeypatch.setattr(replay, "get_llm_client", lambda: pytest.fail("unexpected provider call"))
    result = replay.replay(replay.ReplayRequest(final_prompt="question", **{field: "changed"}))
    assert not result.ok
    assert result.prompt_integrity == "mismatch"
    assert result.input_prompt_sha256 == replay._sha256("question")
    assert not result.sent_prompt_sha256
    assert not result.sent_system_prompt_sha256


def test_frozen_replay_records_input_and_transformed_segments(hermetic, monkeypatch):
    import eval_replay as replay

    calls = []

    def generate(prompt, **kwargs):
        calls.append((prompt, kwargs))
        return "answer"

    monkeypatch.setattr(replay, "get_llm_client", lambda: SimpleNamespace(
        generate_text=generate, last_call_meta={"provider": "mock"},
    ))
    monkeypatch.setattr(replay, "_strategy_transform", lambda system, prompt, **_: (system + "!", prompt + "?"))
    result = replay.replay(replay.ReplayRequest(
        final_prompt="question", system_prompt="system", model="fixture-model",
        expect_prompt_sha256=replay._sha256("question"),
        expect_system_prompt_sha256=replay._sha256("system"),
    ))
    assert result.ok
    assert result.prompt_integrity == "match"
    assert result.input_system_prompt_sha256 == replay._sha256("system")
    assert result.sent_system_prompt_sha256 == replay._sha256("system!")
    assert result.sent_prompt_sha256 == replay._sha256("question?")
    assert calls[0][0] == "question?"
    assert calls[0][1]["system_prompt"] == "system!"
    assert calls[0][1]["model"] == "fixture-model"


def test_codex_evidence_uses_argv_and_structured_events(hermetic, monkeypatch):
    import llm_client as llm

    monkeypatch.setenv("MEMAI_CODEX_MODEL", "fixture-requested")
    monkeypatch.setenv("MEMAI_CODEX_IGNORE_USER_CONFIG", "1")
    calls = []
    events = [
        {"type": "thread.started"},
        {"type": "item.completed", "item": {"id": "0", "type": "agent_message", "text": "web_search"}},
        {"type": "item.started", "item": {"id": "1", "type": "command_execution"}},
        {"type": "item.completed", "item": {"id": "1", "type": "command_execution"}},
        {"type": "turn.completed", "usage": {"input_tokens": 23, "output_tokens": 2}},
    ]

    def fake_run(argv, **kwargs):
        calls.append(argv)
        Path(argv[argv.index("--output-last-message") + 1]).write_text("answer")
        return SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, events)), stderr="private log")

    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    client = llm.LLMClient(provider=llm.CodexCliProvider("/tmp/codex"))
    assert client.generate_text("question", search_mode="disabled") == "answer"
    trace = client.last_call_meta
    assert calls[0][calls[0].index("--model") + 1] == "fixture-requested"
    assert "--ignore-user-config" in calls[0]
    assert "--ignore-rules" in calls[0]
    assert trace["wire_trace"]["requested_model"] == "fixture-requested"
    assert trace["wire_trace"]["exit_code"] == 0
    assert trace["wire_trace"]["completed_tool_items"] == {"command_execution": 1}
    assert trace["tool_calls_actual"] == 1
    assert trace["input_tokens_actual"] == 23
    assert trace["output_tokens_actual"] == 2
    assert trace["first_text_ms"] is None
    assert trace["actual_model"] is None
    assert not trace["actual_search_called"]
    assert "private log" not in str(trace)


def test_subscription_evidence_uses_completion_and_allowlisted_header(hermetic, monkeypatch):
    import chatgpt_http as http
    import chatgpt_plan as plan
    import llm_client as llm

    events = [
        {"type": "response.output_text.delta", "delta": "answer"},
        {"type": "response.web_search_call.completed", "item_id": "search"},
        {"type": "response.completed", "response": {
            "model": "fixture-reported-version",
            "status": "completed",
            "usage": {"input_tokens": 15, "output_tokens": 4},
            "output": [{"type": "web_search_call", "id": "search"}],
        }},
    ]

    def open_response(req, *, timeout):
        response = io.BytesIO("".join(f"data: {json.dumps(event)}\n\n" for event in events).encode())
        response.headers = {"x-request-id": "req_fixture", "ignored": "private header"}
        response.status = 200
        return response

    monkeypatch.setattr(http.urllib.request, "build_opener", lambda *_: SimpleNamespace(open=open_response))
    monkeypatch.setattr(plan, "generate", lambda *_: http.request(http.API + "/responses", stream=True))
    client = llm.LLMClient(provider=llm.ChatGPTPlanProvider())
    assert client.generate_text("question", model="fixture-requested", search_mode="required") == "answer"
    trace = client.last_call_meta
    assert trace["model"] == "fixture-requested"
    assert trace["actual_model"] == "fixture-reported-version"
    assert trace["request_id"] == "req_fixture"
    assert trace["http_status"] == 200
    assert trace["input_tokens_actual"] == 15
    assert trace["output_tokens_actual"] == 4
    assert trace["first_text_ms"] >= 0
    assert trace["tool_calls_actual"] == 1
    assert trace["actual_search_called"]
    assert "private header" not in str(trace)


def test_codex_timeout_keeps_only_allowlisted_transport_events(hermetic, monkeypatch):
    import llm_client as llm

    def time_out(argv, **_):
        events = [
            {"type": "turn.started"},
            {"type": "error", "message": "Reconnecting... private diagnostic"},
            {"type": "item.completed", "item": {
                "type": "error", "message": "Falling back from WebSockets to HTTPS transport. private diagnostic",
            }},
        ]
        raise subprocess.TimeoutExpired(argv, 1, output="\n".join(map(json.dumps, events)).encode())

    monkeypatch.setattr(llm.subprocess, "run", time_out)
    client = llm.LLMClient(provider=llm.CodexCliProvider("/tmp/codex"))
    with pytest.raises(llm.LLMTimeoutError):
        client.generate_text("question")
    meta = client.last_call_meta
    assert meta["wire_trace"]["timed_out"]
    assert meta["wire_trace"]["started_turns"] == 1
    assert meta["wire_trace"]["completed_turns"] == 0
    assert meta["wire_trace"]["reconnect_events"] == 1
    assert meta["wire_trace"]["https_after_websocket"]
    assert meta["actual_search_called"] is None
    assert "private diagnostic" not in str(meta)
