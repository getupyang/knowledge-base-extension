"""Repeatable offline checks for the experimental instrument."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from auth import private_dir
from metrics import calibrate
from run import HERE, SENTINEL, STRATEGY_B, make_matrix, protocol_verified
from report import matching_arms


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_lab_state_cannot_be_created_in_another_checkout(tmp_path):
    another_checkout = tmp_path / "another-checkout"
    another_checkout.mkdir()
    (another_checkout / ".git").touch()
    with pytest.raises(ValueError):
        private_dir(another_checkout / "new-result")


def test_protocol_requires_completion_and_never_accepts_fallback():
    cell = {"runtime": "codex_cli", "model": "fixture"}
    call = {"provider": "codex_cli", "status": "success", "wire_trace": {
        "transport": "codex exec --json", "requested_model": "fixture", "exit_code": 0,
    }}
    assert not protocol_verified(cell, call)
    call["wire_trace"]["completed_turns"] = 1
    assert protocol_verified(cell, call)
    assert not protocol_verified(cell, {**call, "fallback_used": True})
    assert not protocol_verified({**cell, "model": "different"}, call)
    cell["runtime"] = "responses"
    call = {
        "provider": "chatgpt_plan", "status": "success", "http_status": 200, "model": "fixture",
        "wire_trace": {"transport": "sse", "endpoint": "/v1/responses"},
    }
    assert not protocol_verified(cell, call)
    call["wire_trace"]["completion_event"] = "response.completed"
    assert protocol_verified(cell, call)


def test_offline_matrix_rebuilds_context_and_does_not_touch_inherited_state(tmp_path):
    inherited = tmp_path / "inherited"
    inherited.mkdir()
    db = inherited / "comments.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE test_production (value TEXT)")
        conn.execute("INSERT INTO test_production VALUES ('closed fixture')")
    db_hash = file_hash(db)
    output = tmp_path / "run"
    config = json.loads((HERE / "exp001.json").read_text())
    config["phases"]["controlled"]["cases"] = ["C03", "C09"]
    config["phases"]["product"]["cases"] = ["C07"]
    config["phases"]["repeat"]["cases"] = ["C03"]
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config))
    subprocess.run(
        [sys.executable, "-B", str(HERE / "run.py"), "--config", str(config_path), "--design",
         "product", "controlled", "repeat", "--output", str(output)],
        env={**os.environ, "KB_DATA_DIR": str(inherited), "OPENAI_API_KEY": "fixture-never-send",
             "MEMAI_LLM_FALLBACK": "api"},
        check=True, timeout=60, capture_output=True, text=True,
    )
    results = json.loads((output / "results.json").read_text())
    assert len(results) == 18 and file_hash(db) == db_hash
    assert all(r["status"] == "success" and not r["protocol_verified"] and r["score"] is None for r in results)
    assert len({(output / r["id"] / "data" / "comments.db").stat().st_ino for r in results}) == len(results)

    fingerprints = {}
    for result in results:
        trial = output / result["id"]
        execution = json.loads((trial / "request.json").read_text())
        assert "rubric" not in execution["case"] and "calibration" not in execution["case"]
        with sqlite3.connect(trial / "data" / "comments.db") as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
        if result["phase"] != "controlled":
            assert result["context_packs"]
            assert len(result["snapshots"]) == (1 if result["runtime"] == "codex_cli" else 2)
            continue
        assert len(result["snapshots"]) == 1
        answer = result["answer"]
        system = result["snapshots"][0]["system_prompt"]
        prompt = result["snapshots"][0]["final_prompt"]
        is_b = result["strategy"] == "B"
        assert answer.endswith(SENTINEL) == is_b
        assert system.endswith(STRATEGY_B) == is_b
        assert bool(result["context_packs"])
        key = result["case_id"]
        normalized = (system.removesuffix("\n\n" + STRATEGY_B), prompt)
        assert fingerprints.setdefault(key, normalized) == normalized
        if key == "C09":
            assert execution["case"]["profile"].strip() in prompt
        else:
            assert "C09" not in prompt
    assert fingerprints["C03"] != fingerprints["C09"]


def test_judge_has_calibrated_positive_and_negative_contract():
    dataset = json.loads((HERE / "dataset.json").read_text())
    result = calibrate(dataset)
    assert result["passed"] and result["checked"] >= 24


def test_model_profiles_expand_without_cross_model_pairing():
    config = json.loads((HERE / "exp001.json").read_text())
    dataset = json.loads((HERE / "dataset.json").read_text())
    config["model_profiles"] = {
        "second": {
            "codex_cli": {"controlled": {"model": "second-codex"}},
            "responses": {"controlled": {"model": "second-responses"}},
        }
    }
    config["phases"]["repeat"]["cases"] = ["C03"]
    matrix = make_matrix(config, dataset, ["repeat"], ["codex_cli", "responses"], ["default", "second"])
    rows = [row for _, row in matrix]
    assert len(rows) == len({row["id"] for row in rows}) == 16
    assert {r["model"] for r in rows if r["model_profile"] == "second"} == {"second-codex", "second-responses"}
    comparisons = list(matching_arms(rows))
    assert len([key for key, _, _ in comparisons if key.startswith("interaction")]) == 4
    assert all(len({row["model_profile"] for row in arms}) == 1 for _, arms, _ in comparisons)
