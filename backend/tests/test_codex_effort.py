"""Codex effort: isolated configuration and argv checks, no real model calls."""
import os
from pathlib import Path
from types import SimpleNamespace
import pytest

HEADERS = {"Origin": "chrome-extension://" + "a" * 32}


def test_default_and_each_effort_reaches_cli(hermetic, monkeypatch):
    import llm_client as llm
    calls = []
    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text("OK")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    provider = llm.CodexCliProvider(bin_path="/bin/echo")
    monkeypatch.delenv("MEMAI_CODEX_EFFORT", raising=False)
    for value, expected in [(None, "medium"), ("low", "low"), ("medium", "medium"), ("high", "high")]:
        if value is not None:
            monkeypatch.setenv("MEMAI_CODEX_EFFORT", value)
        assert provider.generate_text("fixture", search_mode="disabled") == "OK"
        assert f'model_reasoning_effort="{expected}"' in calls[-1]
        assert provider.last_provider_meta["reasoning_effort"] == expected


def test_invalid_environment_fails_before_subprocess(hermetic, monkeypatch):
    import llm_client as llm
    monkeypatch.setenv("MEMAI_CODEX_EFFORT", "invalid")
    monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: pytest.fail("must not invoke CLI"))
    with pytest.raises(llm.LLMConfigError):
        llm.CodexCliProvider(bin_path="/bin/echo").generate_text("fixture")


def test_config_roundtrip_persistence_and_rejection(hermetic, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    api = hermetic.agent_api
    monkeypatch.setenv("MEMAI_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setattr(api, "_config_file", str(tmp_path / "config"))
    for key in ("MEMAI_LLM_PROVIDER", "MEMAI_LOCAL_AGENT", "MEMAI_LLM_FALLBACK", "MEMAI_CLAUDE_MODEL"):
        monkeypatch.setenv(key, os.environ.get(key, ""))
    monkeypatch.setenv("MEMAI_CODEX_EFFORT", "medium")
    monkeypatch.setattr(api, "get_llm_status", lambda: {
        "selected_provider": os.environ.get("MEMAI_LLM_PROVIDER", "codex_cli"),
        "provider_config": "codex_cli", "codex_cli": {"available": True},
        "claude_code": {"available": True},
    })
    client = TestClient(api.app)
    for value in ("low", "medium", "high"):
        r = client.post("/config/ai", json={"provider": "codex_cli", "codexEffort": value}, headers=HEADERS)
        assert r.status_code == 200, r.text
        assert r.json()["ai"]["codexEffortChoice"] == value
        assert os.environ["MEMAI_CODEX_EFFORT"] == value
        assert f"MEMAI_CODEX_EFFORT={value}" in Path(os.environ["MEMAI_CONFIG_FILE"]).read_text()
    before = Path(os.environ["MEMAI_CONFIG_FILE"]).read_text()
    r = client.post("/config/ai", json={"provider": "codex_cli", "codexEffort": "max"}, headers=HEADERS)
    assert r.status_code == 400
    assert Path(os.environ["MEMAI_CONFIG_FILE"]).read_text() == before
    r = client.post("/config/ai", json={"provider": "claude_code", "claudeModel": "sonnet"}, headers=HEADERS)
    assert r.status_code == 200
    r = client.post("/config/ai", json={"provider": "codex_cli"}, headers=HEADERS)
    assert r.json()["ai"]["codexEffortChoice"] == "high"
    r = client.post("/config/ai", json={"provider": "codex_cli", "codexEffort": None}, headers=HEADERS)
    assert r.json()["ai"]["codexEffortChoice"] == "high"


def test_persisted_effort_refreshes_long_lived_provider(hermetic, monkeypatch, tmp_path):
    import llm_client as llm
    config = tmp_path / "config"
    monkeypatch.setenv("MEMAI_CONFIG_FILE", str(config))
    monkeypatch.setenv("MEMAI_CODEX_EFFORT", "high")  # stale worker environment
    calls = []
    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text("OK")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    provider = llm.CodexCliProvider(bin_path="/bin/echo")
    for effort in ("medium", "low"):
        config.write_text(f"UNRELATED_SECRET=never-read-by-shell\nMEMAI_CODEX_EFFORT={effort}\n")
        assert provider.generate_text("fixture") == "OK"
        assert f'model_reasoning_effort="{effort}"' in calls[-1]
    config.write_text("OTHER_KEY=x\n")
    assert llm.resolve_codex_effort() == "high"
    config.unlink()
    assert llm.resolve_codex_effort() == "high"


def test_invalid_or_unreadable_persisted_setting_fails(hermetic, monkeypatch, tmp_path):
    import llm_client as llm
    config = tmp_path / "config"
    monkeypatch.setenv("MEMAI_CONFIG_FILE", str(config))
    monkeypatch.setenv("MEMAI_CODEX_EFFORT", "medium")
    for text in ("MEMAI_CODEX_EFFORT=invalid\n", "MEMAI_CODEX_EFFORT=\n", "MEMAI_CODEX_EFFORT\n"):
        config.write_text(text)
        with pytest.raises(llm.LLMConfigError):
            llm.resolve_codex_effort()
    config.unlink()
    config.mkdir()  # an unreadable-as-file configuration is not a missing setting
    with pytest.raises(llm.LLMConfigError):
        llm.resolve_codex_effort()


def test_public_status_uses_persisted_effort_and_survives_invalid_file(hermetic, monkeypatch, tmp_path):
    config = tmp_path / "config"
    monkeypatch.setenv("MEMAI_CONFIG_FILE", str(config))
    monkeypatch.setenv("MEMAI_CODEX_EFFORT", "high")
    config.write_text("MEMAI_CODEX_EFFORT=low\n")
    assert hermetic.agent_api._public_ai_status({})["codexEffortChoice"] == "low"
    config.write_text("MEMAI_CODEX_EFFORT=invalid\n")
    assert hermetic.agent_api._public_ai_status({})["codexEffortChoice"] == "invalid"
