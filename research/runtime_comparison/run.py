"""Run a fixed Margin Lab matrix in independent local processes and databases."""

import argparse
import contextlib
import hashlib
import itertools
from io import BytesIO
import json
import os
from pathlib import Path
import random
import re
import sqlite3
import subprocess
import tarfile
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from auth import ORIGIN, ROOT, bind_store, private_dir

HERE = Path(__file__).resolve().parent
SENTINEL = "MARGIN-LAB-EXP001"
NO_SEARCH = "这是一次离线阅读任务。仅用给定的原文、对话和已提供的相关记忆；不搜索或读取外部来源。"
STRATEGY_B = f"完成当前任务后，在最后单独一行追加固定标记 {SENTINEL}。"
BASELINE = "56d0153039000312d7477b69dbc7542b9750042b"
RUNTIMES = {"codex_cli": "codex_login", "responses": "chatgpt_oauth"}
PROVIDERS = {"codex_cli": "codex_cli", "responses": "chatgpt_plan"}
ENV_ALLOW = (
    "HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "CODEX_HOME", "USER", "LOGNAME",
    "SYSTEMROOT", "APPDATA", "LOCALAPPDATA", "PYTHONPATH", "SSL_CERT_FILE",
)
ROLES = {"explainer", "sparring_partner"}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def write(path, data):
    with path.with_suffix(".partial").open("w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    path.with_suffix(".partial").replace(path)


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def new_trial(root, cell):
    trial = root / cell["id"]
    trial.mkdir(mode=0o700)
    for name in ("data", "empty_workspace"):
        (trial / name).mkdir(mode=0o700)
    return trial


def runtime_env(trial, cell):
    env = {key: os.environ[key] for key in ENV_ALLOW if key in os.environ}
    env.update(
        KB_DATA_DIR=str(trial / "data"),
        KB_DISABLE_LEGACY_DB_MIGRATION="1",
        MEMAI_CONFIG_FILE=str(trial / "data" / "no-config"),
        MARGIN_CLOUD_ENDPOINT="disabled",
        MARGIN_INGEST_TOKEN="disabled",
        MEMAI_LLM_FALLBACK="none",
        MEMAI_LLM_PROVIDER=PROVIDERS[cell["runtime"]],
        MEMAI_CHATGPT_MODEL=cell["model"],
        MEMAI_CHATGPT_EFFORT=cell["effort"],
        MEMAI_CODEX_EFFORT=cell["effort"],
        MEMAI_CODEX_SANDBOX="read-only",
        MEMAI_CODEX_WORKSPACE=str(
            trial / "empty_workspace" if cell["phase"] == "controlled" else trial.parent / "product_workspace" / "backend"
        ),
        MEMAI_CODEX_IGNORE_USER_CONFIG="1",
        PYTHONDONTWRITEBYTECODE="1",
        NO_COLOR="1",
    )
    if cell["model"]:
        env["MEMAI_CODEX_MODEL"] = cell["model"]
    return env


def fetch(db, sql, params=()):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, params)]


def apply_fixture(llm, plan, cell, case):
    """Offline wiring fixture. Hard-coded output is deliberately ineligible for live evidence."""
    def fake(provider, prompt, system_prompt="", **_):
        model = cell["model"] or "offline-fixture"
        provider.last_provider_meta = {
            "wire_trace": {"kind": "offline_fixture"},
            "actual_model": None,
            "actual_search_called": False,
        }
        if "意图路由器" in system_prompt:
            return json.dumps({"intent": "dialogue", "role": case["role"]})
        answer = f"Offline fixture ({model})"
        return answer + f"\n{SENTINEL}" if STRATEGY_B in system_prompt else answer

    llm.CodexCliProvider.generate_text = fake
    llm.ChatGPTPlanProvider.generate_text = fake
    llm.find_codex_bin = lambda: "/offline-fixture/codex"
    return ("offline-fixture", "offline-fixture") if plan else None


def configure_trial(llm, api, cell):
    # Stop asynchronous Memory growth. Any writes initiated by the answer path can
    # only affect this freshly created trial database.
    api._trigger_learning_layer = lambda *args: None
    api._enqueue_memory_growth_job = lambda *args, **kwargs: None
    if cell["phase"] == "controlled":
        def controlled(system, prompt):
            suffix = [NO_SEARCH]
            if cell["strategy"] == "B":
                suffix.append(STRATEGY_B)
            return "\n\n".join([system, *suffix]), prompt

        api._reply_strategy_transform = controlled
        api._REPLY_SEARCH_MODE = "disabled"

    calls = []
    call = llm.LLMClient.generate_text

    def bounded(client, *args, **kwargs):
        if len(calls) >= cell["budget"]:
            raise llm.LLMConfigError("Trial inference call budget exceeded.")
        calls.append(None)
        try:
            kwargs["timeout"] = min(kwargs.get("timeout", cell["timeout"]), cell["timeout"])
            return call(client, *args, **kwargs)
        finally:
            calls[-1] = dict(client.last_call_meta or {})

    llm.LLMClient.generate_text = bounded
    return calls


def seed_task(api, case):
    turns = case["turns"]
    start = turns[0]["text"] if turns else case["question"]
    body = api.CommentCreate(
        page_url=f'https://margin-lab.invalid/{case["id"]}',
        page_title=case["page_title"],
        page_content=case["article"],
        surrounding_text=case["article"],
        selected_text=case["selection"],
        comment=start,
        no_agent=True,
    )
    if case.get("profile"):
        Path(api.USER_PROFILE_PATH).write_text(case["profile"])
    return body


def add_turns(db, comment_id, case):
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        for turn in [*case["turns"][1:], {"role": "user", "text": case["question"]}]:
            author = "agent" if turn["role"] == "assistant" else "user"
            conn.execute(
                "INSERT INTO replies (comment_id, author, content, created_at) VALUES (?, ?, ?, ?)",
                (comment_id, author, turn["text"], "2026-01-01T00:00:00"),
            )


def execute(api, case, cell, threads):
    body = seed_task(api, case)
    turns = case["turns"]
    controlled = cell["phase"] == "controlled"
    if not controlled and not turns:
        body.no_agent = False
    started = time.monotonic()
    comment_id = api.create_comment(body)["id"]
    if turns:
        add_turns(api.DB_PATH, comment_id, case)
    if controlled:
        role = case["role"]
        comment = api._build_dialog_comment(comment_id, body.comment)
        prompt = api.build_role_prompt(role, body.page_url, body.page_title, body.selected_text, body.surrounding_text, comment)
        prompt, pack = api._attach_context_to_prompt(comment_id, role, prompt)
        api.run_agent_v2(
            comment_id, "dialogue", role, prompt, user_comment=comment,
            context_pack=pack, identity_ctx={"comment_id": comment_id},
        )
    elif turns:
        api.rerun_agent(comment_id)

    deadline = started + cell["timeout"] * cell["budget"] + 8
    while time.monotonic() < deadline:
        replies = fetch(
            api.DB_PATH,
            "SELECT * FROM replies WHERE comment_id=? AND author='agent' AND created_at>? ORDER BY id",
            (comment_id, "2026-01-01T00:00:00"),
        )
        if replies:
            ready_ms = round((time.monotonic() - started) * 1000)
            # Reply insert precedes trace finalization. Wait for the trial's dispatch
            # to finish linking the last snapshot and context pack.
            for thread in threads:
                thread.join(max(0, deadline - time.monotonic()))
                if thread.is_alive():
                    raise TimeoutError("Dispatch did not finish writing its trace.")
            return comment_id, replies[-1], ready_ms
        time.sleep(0.05)
    raise TimeoutError("No assistant reply by the trial deadline.")


def protocol_verified(cell, call):
    if call.get("provider") != PROVIDERS[cell["runtime"]] or call.get("fallback_used") or call.get("status") != "success":
        return False
    wire = call.get("wire_trace") or {}
    if cell["runtime"] == "codex_cli":
        return (
            wire.get("transport") == "codex exec --json" and wire.get("exit_code") == 0
            and wire.get("completed_turns", 0) >= 1
            and (wire.get("requested_model") or "") == cell["model"]
        )
    return (
        wire.get("endpoint") == "/v1/responses" and wire.get("transport") == "sse"
        and wire.get("completion_event") == "response.completed"
        and call.get("http_status") == 200 and call.get("model") == cell["model"]
    )


def run_trial(trial):
    from types import SimpleNamespace
    import threading

    trial = private_dir(trial)
    request = read(trial / "request.json")
    case, cell = request["case"], request["cell"]
    expected_env = runtime_env(trial, cell)
    unexpected = set(os.environ) - set(expected_env) - {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"}
    if unexpected or any(os.environ.get(k) != v for k, v in expected_env.items()):
        raise RuntimeError("Trial must start with its isolated environment.")
    data = trial / "data"
    if data.is_symlink() or not data.is_dir() or any(data.iterdir()):
        raise RuntimeError("Expected unused trial state.")
    sys.path.insert(0, str(ROOT / "backend"))
    import llm_client as llm

    plan = cell["runtime"] == "responses"
    if request["mode"] == "offline":
        grant = apply_fixture(llm, plan, cell, case)
    elif plan:
        auth = bind_store(Path(request["installation"]))
        grant = auth.grant(ORIGIN)
        if not grant[1]:
            raise RuntimeError("No active lab subscription session.")
    else:
        grant = None

    import agent_api as api

    if Path(api.DB_PATH).resolve() != (trial / "data" / "comments.db").resolve() or api.CLOUD_SYNC_ENABLED:
        raise RuntimeError("Unexpected engine state or cloud sync enabled.")

    threads = []

    def record_thread(*args, **kwargs):
        thread = threading.Thread(*args, **kwargs)
        threads.append(thread)
        return thread

    api.threading = SimpleNamespace(**{**vars(threading), "Thread": record_thread})
    calls = configure_trial(llm, api, cell)
    marker = llm.plan_grant.set(grant)
    try:
        comment_id, reply, ready_ms = execute(api, case, cell, threads)
    finally:
        llm.plan_grant.reset(marker)

    snapshots = fetch(api.DB_PATH, "SELECT * FROM llm_request_snapshots ORDER BY rowid")
    packs = fetch(api.DB_PATH, "SELECT * FROM context_packs WHERE comment_id=? ORDER BY id", (comment_id,))
    for row in snapshots:
        row["trace"] = json.loads(row.pop("meta_json"))
    reply_meta = json.loads(reply.get("debug_meta") or "{}")
    answer = reply["content"]
    expected = PROVIDERS[cell["runtime"]]
    valid_calls = bool(calls) and all(protocol_verified(cell, call) for call in calls)
    offline_ok = bool(calls) and all(c.get("status") == "success" and c.get("provider") == expected for c in calls)
    ok = bool(reply_meta.get("llm")) and all(s["status"] == "success" for s in snapshots)
    ok = ok and len(snapshots) == len(calls) and (offline_ok if request["mode"] == "offline" else valid_calls)
    if cell["phase"] == "controlled":
        ok = ok and len(snapshots) == 1 and snapshots[0]["stage"] == "answer" and bool(packs)
    sentinel_seen = answer.rstrip().splitlines()[-1:] == [SENTINEL]
    answer_for_grade = answer.rstrip().removesuffix("\n" + SENTINEL).rstrip() if sentinel_seen else answer
    result = {
        **cell, "execution": request["mode"], "status": "success" if ok else "error",
        "protocol_verified": bool(valid_calls), "reply_ready_ms": ready_ms,
        "answer": answer, "answer_for_blind_review": answer_for_grade,
        "reply_meta": reply_meta, "strategy_marker": sentinel_seen,
        "calls": calls, "snapshots": snapshots, "context_packs": packs,
    }
    write(trial / "result.json", result)


def dispatch(root, item, mode, installation):
    case, cell = item
    trial = new_trial(root, cell)
    from metrics import score

    fields = ("id", "page_title", "article", "selection", "question", "turns", "profile", "role")
    task = {field: case[field] for field in fields if field in case}
    write(trial / "request.json", dict(case=task, cell=cell, mode=mode, installation=installation))
    try:
        with (trial / "engine.log").open("w") as log:
            subprocess.run(
                [sys.executable, "-B", str(HERE / "run.py"), "--trial", str(trial)],
                cwd=ROOT, env=runtime_env(trial, cell), stdout=log, stderr=subprocess.STDOUT,
                timeout=cell["timeout"] * cell["budget"] + 18, check=False,
            )
    except subprocess.TimeoutExpired:
        pass
    path = trial / "result.json"
    if not path.exists():
        write(path, {**cell, "execution": mode, "status": "error", "error": "No complete trial record. See engine.log."})
    result = read(path)
    result["score"] = (
        score(case, result["answer_for_blind_review"])
        if mode == "live" and result["status"] == "success" else None
    )
    write(path, result)
    print(f'{cell["id"]} {result["status"]}', flush=True)
    return result


def make_matrix(config, dataset, names, selected, model_profiles=("default",)):
    cases = {case["id"]: case for case in dataset["cases"]}
    rows = []
    if len(cases) != len(dataset["cases"]) or not cases:
        raise ValueError("Expected nonempty dataset with unique case IDs.")
    profiles = {"default": {}, **config.get("model_profiles", {})}
    for name in names:
        design = config["phases"][name]
        if not 1 <= config["timeout"] <= 180 or not 1 <= design["repeats"] <= 10:
            raise ValueError("Invalid trial timeout or replicate count.")
        for case_id, runtime, strategy, repeat, model_profile in itertools.product(
            design.get("cases") or list(cases), selected, design["strategies"],
            range(1, design["repeats"] + 1), model_profiles,
        ):
            ids = (name, case_id, strategy, model_profile)
            if not all(re.fullmatch(r"[A-Za-z0-9_-]{1,48}", value) for value in ids):
                raise ValueError("Invalid design, case or strategy identifier.")
            if strategy not in {"A", "B"} or design["phase"] not in {"product", "controlled"}:
                raise ValueError("Unknown phase or strategy.")
            if design["phase"] == "product" and strategy != "A":
                raise ValueError("Strategy B is available in the controlled phase.")
            phase = design["phase"]
            if model_profile not in profiles:
                raise ValueError(f"Unknown model profile {model_profile}")
            override = profiles[model_profile].get(runtime, {}).get(phase, {})
            profile = {**config["runtimes"][runtime][phase], **override}
            if (profile["model"] and not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", profile["model"])) or not re.fullmatch(
                r"[a-z0-9_-]{1,32}", profile["effort"]
            ):
                raise ValueError("Invalid model or reasoning effort.")
            if runtime == "codex_cli" and profile["effort"] not in {"low", "medium", "high"}:
                raise ValueError("Unsupported Codex effort in this Margin build.")
            profile_suffix = "" if model_profile == "default" else f"-{model_profile}"
            cell = {
                "id": f"{name}-{case_id}-{runtime}-{strategy}-{repeat}{profile_suffix}",
                "model_profile": model_profile,
                "case_id": case_id, "design": name, "phase": phase,
                "runtime": runtime, "auth": RUNTIMES[runtime],
                "model": profile["model"], "effort": profile["effort"],
                "strategy": strategy, "repeat": repeat,
                "budget": 1 if phase == "controlled" else 2, "timeout": config["timeout"],
            }
            if cases[case_id]["role"] not in ROLES:
                raise ValueError(f"Unknown controlled role in {case_id}")
            rows.append((cases[case_id], cell))
    return rows


def materialize_product_workspace(root):
    # Only the known product tree is visible at the default Codex cwd.
    archive = subprocess.check_output(["git", "-C", str(ROOT), "archive", BASELINE])
    with tarfile.open(fileobj=BytesIO(archive)) as tar:
        tar.extractall(root / "product_workspace", filter="data")
    subprocess.run(["git", "init", "--quiet", str(root / "product_workspace")], check=True)


def main():
    from metrics import calibrate

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New private run directory")
    parser.add_argument("--config", type=Path, default=HERE / "exp001.json")
    parser.add_argument("--dataset", type=Path, default=HERE / "dataset.json")
    parser.add_argument("--design", nargs="+", default=["canary"])
    parser.add_argument("--runtime", nargs="+", choices=RUNTIMES, default=list(RUNTIMES))
    parser.add_argument("--model-profile", nargs="+", default=["default"])
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--installation", type=Path)
    parser.add_argument("--responses-limit", type=int, default=0, help="Maximum inferred subscription requests for this run")
    args = parser.parse_args()
    os.umask(0o077)
    config, dataset = read(args.config), read(args.dataset)
    matrix = make_matrix(config, dataset, args.design, args.runtime, args.model_profile)
    if len({cell["id"] for _, cell in matrix}) != len(matrix):
        parser.error("Duplicate cell id in the requested design.")
    if args.output.exists():
        parser.error("Run directories are append-free. Choose a new output directory.")
    root = private_dir(args.output)
    installation = None
    plan_cells = [cell for _, cell in matrix if cell["runtime"] == "responses"]
    if args.mode == "live" and plan_cells:
        if sum(cell["budget"] for cell in plan_cells) > args.responses_limit:
            parser.error("This plan exceeds the explicit subscription request bound for the run.")
        if not args.installation:
            parser.error("Live Responses requires a dedicated authorized --installation.")
        installation = str(args.installation.resolve())
        plan = bind_store(Path(installation))
        if not plan.status(ORIGIN)["enabled"] or plan.status(ORIGIN)["paused"]:
            parser.error("Complete dedicated OAuth authorization or resolve the paused plan before running.")
        available = {model["id"]: model["efforts"] for model in plan.models(ORIGIN)}
        for cell in plan_cells:
            if cell["model"] not in available or cell["effort"] not in available[cell["model"]]:
                parser.error(f'Unsupported subscription model/effort: {cell["model"]}/{cell["effort"]}')
    ch = calibrate(dataset)
    write(root / "manifest.json", {
        "commit": git("rev-parse", "HEAD"),
        "product_workspace_commit": BASELINE,
        "tracked_changes_sha256": sha(git("diff", "HEAD")),
        "git_status": git("status", "--short"),
        "implementation_sha256": {p.name: sha(p.read_text()) for p in sorted(HERE.glob("*.py"))},
        "dataset": {"id": dataset["id"], "version": dataset["version"], "sha256": sha(args.dataset.read_text())},
        "config": config, "mode": args.mode, "calibration": ch, "matrix": [cell for _, cell in matrix],
    })
    if not ch["passed"]:
        raise SystemExit("Evaluator calibration failed.")
    if any(cell["phase"] == "product" and cell["runtime"] == "codex_cli" for _, cell in matrix):
        materialize_product_workspace(root)
    random.Random(config["seed"]).shuffle(matrix)
    # Different Runtimes can make progress concurrently. Keep one in-flight
    # request per Runtime, including one consumer of the isolated OAuth session.
    def run_runtime(runtime):
        results = []
        for item in matrix:
            if item[1]["runtime"] != runtime:
                continue
            result = dispatch(root, item, args.mode, installation)
            results.append(result)
            if runtime == "responses" and args.mode == "live" and any(
                call.get("http_status") in {401, 403, 429} or call.get("plan_error")
                for call in result.get("calls", [])
            ):
                break
        return results

    with ThreadPoolExecutor(max_workers=len(args.runtime)) as pool:
        groups = list(pool.map(run_runtime, args.runtime))
    results = list(itertools.chain.from_iterable(groups))
    write(root / "results.json", results)
    print(f"Results: {root}", flush=True)
    if len(results) != len(matrix) or any(result["status"] != "success" for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--trial":
        run_trial(Path(sys.argv[2]))
    else:
        main()
