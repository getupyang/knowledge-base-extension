#!/usr/bin/env python3
"""
Provider-agnostic LLM client for mem-ai.

The product can run in two cost/capability modes:
- local subscription-backed CLIs (Claude Code / Codex) when available
- OpenAI-compatible APIs when local CLIs are absent or explicitly disabled
"""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


class LLMError(Exception):
    """Base class for provider errors."""


class LLMConfigError(LLMError):
    """No usable provider is configured."""


class LLMTimeoutError(LLMError):
    """Provider did not finish before timeout."""


class LLMCallError(LLMError):
    """Provider returned an execution/API error."""


def _is_ssl_certificate_error(error: urllib.error.URLError) -> bool:
    reason = getattr(error, "reason", None)
    return isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(error)


def _ssl_certificate_hint(error: urllib.error.URLError) -> str:
    py_version = f"{sys.version_info.major}.{sys.version_info.minor}"
    return (
        "api ssl certificate error: Python 无法验证模型 API 的 HTTPS 证书。"
        f"如果你用的是 macOS python.org 安装的 Python {py_version}，请在这台电脑运行："
        f" /Applications/Python\\ {py_version}/Install\\ Certificates.command"
        "；然后重新执行 bash start.sh。"
        "如果你开启了 HTTPS 代理，请关闭代理测试，或把代理根证书安装到这台 Mac/Python 信任链。"
        f" 原始错误：{error}"
    )


def _env_truthy(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _find_executable(env_name: str, command: str, extra_paths: list[str]) -> Optional[str]:
    configured = os.environ.get(env_name)
    candidates = [configured, *extra_paths, shutil.which(command)]
    for candidate in candidates:
        if not candidate:
            continue
        path = shutil.which(candidate) if os.path.basename(candidate) == candidate else None
        path = path or os.path.expanduser(candidate)
        if os.path.exists(path):
            if os.access(path, os.X_OK) or os.name == "nt":
                return path
    return None


def _windows_npm_bin(command: str) -> list[str]:
    if os.name != "nt":
        return []
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return []
    npm_dir = Path(appdata) / "npm"
    return [
        str(npm_dir / f"{command}.cmd"),
        str(npm_dir / f"{command}.exe"),
        str(npm_dir / f"{command}.bat"),
    ]


def find_claude_bin() -> Optional[str]:
    return _find_executable(
        "MEMAI_CLAUDE_BIN",
        "claude",
        [
            os.environ.get("KB_CLAUDE_BIN") or "",
            os.environ.get("CLAUDE_BIN") or "",
            *_windows_npm_bin("claude"),
            "~/.npm-global/bin/claude",
            "/opt/homebrew/bin/claude",
            "/usr/local/bin/claude",
        ],
    )


def find_codex_bin() -> Optional[str]:
    return _find_executable(
        "MEMAI_CODEX_BIN",
        "codex",
        [
            *_windows_npm_bin("codex"),
            "~/.npm-global/bin/codex",
            "/opt/homebrew/bin/codex",
            "/usr/local/bin/codex",
        ],
    )


def _provider_enabled(name: str, default: bool = True) -> bool:
    env_name = {
        "claude_code": "MEMAI_CLAUDE_CODE_ENABLED",
        "codex_cli": "MEMAI_CODEX_ENABLED",
    }.get(name)
    if not env_name:
        return default
    return _env_truthy(env_name, default=default)


def _api_key() -> Optional[str]:
    for key in (
        "MEMAI_LLM_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENAI_API_KEY",
        "DASHSCOPE_API_KEY",
        "QWEN_API_KEY",
        "BAILIAN_API_KEY",
        "DEEPSEEK_API_KEY",
        "MOONSHOT_API_KEY",
        "KIMI_API_KEY",
    ):
        value = os.environ.get(key)
        if value:
            return value
    return None


def _api_base_url() -> str:
    explicit = (
        os.environ.get("MEMAI_LLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or os.environ.get("OPENAI_API_BASE")
        or os.environ.get("DASHSCOPE_BASE_URL")
        or os.environ.get("QWEN_BASE_URL")
        or os.environ.get("BAILIAN_BASE_URL")
    )
    if explicit:
        return explicit.rstrip("/")
    if os.environ.get("OPENROUTER_API_KEY"):
        return "https://openrouter.ai/api/v1"
    if os.environ.get("DASHSCOPE_API_KEY") or os.environ.get("QWEN_API_KEY") or os.environ.get("BAILIAN_API_KEY"):
        return "https://dashscope.aliyuncs.com/compatible-mode/v1"
    if os.environ.get("DEEPSEEK_API_KEY"):
        return "https://api.deepseek.com"
    if os.environ.get("MOONSHOT_API_KEY") or os.environ.get("KIMI_API_KEY"):
        return "https://api.moonshot.ai/v1"
    return "https://api.openai.com/v1"


def _default_model(base_url: str) -> str:
    configured = os.environ.get("MEMAI_LLM_MODEL") or os.environ.get("OPENAI_MODEL")
    if configured:
        return configured
    if "deepseek" in base_url:
        return "deepseek-chat"
    if "dashscope" in base_url or "aliyuncs.com/compatible-mode" in base_url:
        return "qwen3.5-plus"
    if "moonshot" in base_url:
        return "kimi-latest"
    if "openrouter" in base_url:
        return "openai/gpt-4o-mini"
    return "gpt-4o-mini"


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("HOME", str(Path.home()))
    path = env.get("PATH", "")
    extras = ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".npm-global/bin")]
    if os.name == "nt" and os.environ.get("APPDATA"):
        extras.insert(0, str(Path(os.environ["APPDATA"]) / "npm"))
    existing_parts = [part for part in path.split(os.pathsep) if part]
    for extra in extras:
        if extra and extra not in existing_parts:
            existing_parts.insert(0, extra)
    path = os.pathsep.join(existing_parts)
    env["PATH"] = path
    return env


def _claude_base_url() -> str:
    return (
        os.environ.get("MEMAI_CLAUDE_BASE_URL")
        or os.environ.get("ANTHROPIC_BASE_URL")
        or ""
    ).rstrip("/")


def _claude_child_env() -> dict[str, str]:
    env = _child_env()
    aliases = {
        "MEMAI_CLAUDE_API_KEY": "ANTHROPIC_API_KEY",
        "MEMAI_CLAUDE_AUTH_TOKEN": "ANTHROPIC_AUTH_TOKEN",
        "MEMAI_CLAUDE_BASE_URL": "ANTHROPIC_BASE_URL",
        "MEMAI_CLAUDE_CODE_OAUTH_TOKEN": "CLAUDE_CODE_OAUTH_TOKEN",
    }
    for source, target in aliases.items():
        value = os.environ.get(source)
        if value:
            env[target] = value
    base_url = _claude_base_url()
    if base_url:
        env["ANTHROPIC_BASE_URL"] = base_url
    return env


def _combine_prompt(prompt: str, system_prompt: str = "") -> str:
    if not system_prompt:
        return prompt
    return f"{system_prompt.strip()}\n\n---\n\n{prompt}"


def _normalize_search_mode(raw: Optional[str], default: str = "auto") -> str:
    value = (raw if raw is not None else default).strip().lower()
    if not value:
        value = default
    if value in {"0", "false", "no", "n", "off", "disable", "disabled", "none"}:
        return "disabled"
    if value in {"1", "true", "yes", "y", "on", "enable", "enabled"}:
        return "auto"
    if value in {"auto", "cached", "live", "required"}:
        return value
    return default


def _search_mode_for(provider_key: str, requested: Optional[str], default: str = "auto") -> str:
    if requested:
        return _normalize_search_mode(requested, default=default)
    provider_env = os.environ.get(f"MEMAI_{provider_key}_WEB_SEARCH")
    if provider_env is not None:
        return _normalize_search_mode(provider_env, default=default)
    global_env = os.environ.get("MEMAI_WEB_SEARCH")
    if global_env is not None:
        return _normalize_search_mode(global_env, default=default)
    return _normalize_search_mode(None, default=default)


def _json_loads_lines(text: str) -> list[Any]:
    items: list[Any] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return items


def _contains_key_or_value(value: Any, needle: str) -> bool:
    if isinstance(value, dict):
        return any(
            needle in str(k).lower() or _contains_key_or_value(v, needle)
            for k, v in value.items()
        )
    if isinstance(value, list):
        return any(_contains_key_or_value(v, needle) for v in value)
    return needle in str(value).lower()


def _extract_response_text(payload: dict[str, Any]) -> str:
    if isinstance(payload.get("output_text"), str):
        return payload["output_text"]
    parts: list[str] = []
    for item in payload.get("output", []) or []:
        if item.get("type") != "message":
            continue
        for content in item.get("content", []) or []:
            text = content.get("text") or content.get("output_text")
            if isinstance(text, str):
                parts.append(text)
    if parts:
        return "\n".join(parts)
    return json.dumps(payload, ensure_ascii=False)


class BaseProvider:
    name = "base"

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        timeout: int = 120,
        model: Optional[str] = None,
        search_mode: Optional[str] = None,
    ) -> str:
        raise NotImplementedError


# Only the API can issue this capability. Worker, replay and learning threads
# start without it. Keep the billing path fixed across router and answer.
plan_grant = ContextVar("plan_grant", default=None)


class ChatGPTPlanProvider(BaseProvider):
    name = "chatgpt_plan"
    base_url = "https://api.openai.com/v1"

    def __init__(self):
        self.model = os.getenv("MEMAI_CHATGPT_MODEL", "")
        self.effort = os.getenv("MEMAI_CHATGPT_EFFORT", "")

    def generate_text(self, prompt, system_prompt="", timeout=120, model=None, search_mode=None):
        import chatgpt_plan as plan
        self.last_provider_meta = dict(
            actual_model=None, input_tokens_actual=None, output_tokens_actual=None,
            first_text_ms=None, tool_calls_actual=None, actual_search_called=None,
            wire_trace={"endpoint": "/v1/responses", "transport": "sse"},
        )
        try:
            result = plan.generate(plan_grant.get(), model or self.model, self.effort,
                                   prompt, system_prompt, search_mode, timeout)
        except plan.PlanError as e:
            # Keep diagnostic identifiers, never the upstream body or arbitrary error strings.
            code = e.code if e.code in plan.http.INVALID | {"limit", "rate_limit_exceeded"} else ""
            self.last_provider_meta.update(http_status=e.status, request_id=e.request_id, plan_error=code)
            raise LLMCallError(str(e)) from None
        content, searched = result
        self.last_provider_meta.update(getattr(result, "trace", {}))
        self.last_provider_meta.update(search_mode=search_mode, search_used=searched, actual_search_called=searched)
        return content


class MockProvider(BaseProvider):
    name = "mock"

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        timeout: int = 120,
        model: Optional[str] = None,
        search_mode: Optional[str] = None,
    ) -> str:
        self.last_provider_meta = {
            "search_mode": _normalize_search_mode(search_mode, default="disabled"),
            "search_capability": "mock",
            "actual_search_called": False,
        }
        if os.environ.get("MEMAI_MOCK_RESPONSE"):
            return os.environ["MEMAI_MOCK_RESPONSE"]
        if "intent" in prompt and "role" in prompt:
            return json.dumps(
                {
                    "intent": "dialogue",
                    "role": "sparring_partner",
                    "confidence": 0.5,
                    "plan": "",
                    "learned": [],
                    "quick_response": "",
                },
                ensure_ascii=False,
            )
        return "MOCK_LLM_RESPONSE"


# ── 模型档位（PRD 2026-08-18：用户可配 + 双层防腐）──
# 第一层防腐：出厂默认用官方稳定别名（CLI 自己解析到当代最新款），绝不写死具体
# 型号——型号会下线，别名不会。第二层防腐：别名也失效时，运行时剥掉 --model
# 退回终端默认重试（见 ClaudeCodeProvider.generate_text），产品永不因模型名挂死。
DEFAULT_CLAUDE_MODEL_ALIAS = "sonnet"
CLAUDE_MODEL_FOLLOW_CLI = "follow_cli"  # 用户显式选择"跟随终端设置"


def resolve_claude_model(explicit: Optional[str] = None) -> Optional[str]:
    """档位解析：显式参数 > MEMAI_CLAUDE_MODEL > 出厂默认 sonnet；follow_cli → None（不传 --model）。"""
    value = (explicit or os.environ.get("MEMAI_CLAUDE_MODEL", "") or DEFAULT_CLAUDE_MODEL_ALIAS).strip()
    if value.lower() == CLAUDE_MODEL_FOLLOW_CLI:
        return None
    return value


class ClaudeCodeProvider(BaseProvider):
    name = "claude_code"

    def __init__(self, bin_path: Optional[str] = None):
        self.bin_path = bin_path or find_claude_bin()
        if not self.bin_path:
            raise LLMConfigError("Claude Code CLI not found")
        self.last_provider_meta: dict[str, Any] = {}

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        timeout: int = 120,
        model: Optional[str] = None,
        search_mode: Optional[str] = None,
    ) -> str:
        effective_search_mode = _search_mode_for("CLAUDE", search_mode, default="auto")
        search_enabled = effective_search_mode != "disabled"
        model = resolve_claude_model(model)
        cmd = [self.bin_path, "-p", prompt, "--output-format", "json"]
        if system_prompt:
            cmd.extend(["--append-system-prompt", system_prompt])
        if model:
            cmd.extend(["--model", model])
        if search_enabled:
            tools = os.environ.get("MEMAI_CLAUDE_TOOLS", "WebSearch,WebFetch").strip()
            allowed_tools = os.environ.get("MEMAI_CLAUDE_ALLOWED_TOOLS", "WebSearch,WebFetch").strip()
            if tools:
                cmd.extend(["--tools", tools])
            if allowed_tools:
                cmd.extend(["--allowedTools", allowed_tools])
        # The old agent_api path used this flag for non-interactive background
        # calls. Keep it as the compatibility default; users can set
        # MEMAI_CLAUDE_SKIP_PERMISSIONS=0 to disable it.
        if _env_truthy("MEMAI_CLAUDE_SKIP_PERMISSIONS", default=True):
            cmd.append("--dangerously-skip-permissions")
        self.last_provider_meta = {
            "search_mode": effective_search_mode,
            "search_capability": "claude_code_tools" if search_enabled else "disabled",
            "actual_search_called": None,
            "claude_tools": os.environ.get("MEMAI_CLAUDE_TOOLS", "WebSearch,WebFetch") if search_enabled else "",
            "claude_allowed_tools": os.environ.get("MEMAI_CLAUDE_ALLOWED_TOOLS", "WebSearch,WebFetch") if search_enabled else "",
            "claude_system_prompt_mode": "append_system_prompt" if system_prompt else "none",
        }
        def _run(run_cmd):
            try:
                return subprocess.run(
                    run_cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env=_claude_child_env(),
                )
            except subprocess.TimeoutExpired as e:
                raise LLMTimeoutError(f"claude_code timeout after {timeout}s") from e

        result = _run(cmd)
        if result.returncode != 0 and model:
            # 第二层防腐（PRD 2026-08-18）：档位别名/型号不可用时剥掉 --model
            # 退回终端默认重试一次——产品不因模型名下线而挂死。重试也失败则报原错。
            stripped = []
            skip_next = False
            for arg in cmd:
                if skip_next:
                    skip_next = False
                    continue
                if arg == "--model":
                    skip_next = True
                    continue
                stripped.append(arg)
            print(f"[llm] claude --model {model} 调用失败（exit {result.returncode}），剥掉档位退回终端默认重试")
            self.last_provider_meta["model_fallback_from"] = model
            retry = _run(stripped)
            if retry.returncode == 0:
                result = retry
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "")[:1000]
            raise LLMCallError(f"claude_code exit {result.returncode}: {detail}")
        try:
            data = json.loads(result.stdout)
            api_error_status = data.get("api_error_status")
            if api_error_status:
                detail = data.get("result") or data.get("message") or result.stdout
                raise LLMCallError(f"claude_code api_error_status {api_error_status}: {str(detail)[:1000]}")
            if data.get("is_error") is True:
                detail = data.get("result") or data.get("message") or result.stdout
                raise LLMCallError(f"claude_code error: {str(detail)[:1000]}")
            # 搜索可观测性：从 CLI JSON 的 usage/modelUsage 里挖 web search 次数。
            # 拿不到就保持 None（诚实的「未知」），绝不猜。
            try:
                ws = None
                usage = data.get("usage") or {}
                if isinstance(usage, dict):
                    stu = usage.get("server_tool_use") or {}
                    if isinstance(stu, dict) and stu.get("web_search_requests") is not None:
                        ws = int(stu["web_search_requests"])
                if ws is None:
                    mu = data.get("modelUsage") or {}
                    if isinstance(mu, dict):
                        counts = [int(v.get("webSearchRequests", 0)) for v in mu.values()
                                  if isinstance(v, dict) and v.get("webSearchRequests") is not None]
                        if counts:
                            ws = sum(counts)
                if ws is not None:
                    self.last_provider_meta["actual_search_called"] = bool(ws)
                    self.last_provider_meta["web_search_requests"] = ws
            except Exception:
                pass  # 观测失败不影响回复本身
            return data.get("result", result.stdout)
        except json.JSONDecodeError:
            return result.stdout


CODEX_EFFORT_CHOICES = frozenset({"low", "medium", "high"})


def resolve_codex_effort() -> str:
    """Read the persisted choice per call so API and long-lived workers agree.

    Only this scalar is read; the file is never sourced or executed. Missing file
    or key falls back to env/default, but an unreadable/invalid choice fails closed.
    """
    effort = (os.environ.get("MEMAI_CODEX_EFFORT") or "medium").strip().lower()
    config_path = Path(os.path.expanduser(os.environ.get("MEMAI_CONFIG_FILE") or "~/.kb_config"))
    persisted = []
    try:
        with config_path.open(encoding="utf-8") as config:
            for line in config:
                key, separator, value = line.strip().partition("=")
                if key.strip() != "MEMAI_CODEX_EFFORT":
                    continue
                if not separator:
                    raise LLMConfigError("MEMAI_CODEX_EFFORT assignment is malformed")
                persisted.append(value.strip().lower())
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError) as exc:
        raise LLMConfigError("Cannot read Margin Codex effort configuration") from exc
    if len(persisted) > 1:
        raise LLMConfigError("MEMAI_CODEX_EFFORT is defined more than once")
    if persisted:
        effort = persisted[0]
    if effort not in CODEX_EFFORT_CHOICES:
        raise LLMConfigError("MEMAI_CODEX_EFFORT must be low, medium or high")
    return effort


_CODEX_ISOLATION_FEATURES = (
    "apps", "hooks", "memories", "plugins", "remote_plugin", "shell_tool", "shell_snapshot",
    "skill_mcp_dependency_install", "multi_agent", "multi_agent_v2",
)
_CODEX_TOOL_ITEMS = {
    "command_execution", "mcp_tool_call", "web_search", "file_change",
    "collab_tool_call", "collab_agent_tool_call", "dynamic_tool_call",
}


def _codex_model(explicit: Optional[str]) -> Optional[str]:
    return explicit or os.environ.get("MEMAI_CODEX_MODEL", "").strip() or None


def _observe_codex_events(events: list, meta: dict) -> None:
    tools: dict[str, set] = {}
    started = completed = reconnects = 0
    https_after_websocket = False
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "turn.started":
            started += 1
        if kind == "error" and str(event.get("message", "")).startswith("Reconnecting..."):
            reconnects += 1
        if kind == "turn.completed":
            completed += 1
            model = event.get("model")
            if isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", model):
                meta["actual_model"] = model
                meta["wire_trace"]["model_evidence"] = "turn.completed.model"
            usage = event.get("usage") or {}
            for key in ("input_tokens", "output_tokens"):
                value = usage.get(key) if isinstance(usage, dict) else None
                if type(value) is int and value >= 0:
                    meta[key + "_actual"] = value
        item = event.get("item")
        item = item if isinstance(item, dict) else {}
        tool = item.get("type") if kind == "item.completed" else None
        if tool == "error" and str(item.get("message", "")).startswith("Falling back from WebSockets to HTTPS transport"):
            https_after_websocket = True
        if kind == "tool_call" and event.get("tool") == "web_search":
            tool = "web_search"
        if isinstance(tool, str) and tool in _CODEX_TOOL_ITEMS:
            ids = tools.setdefault(tool, set())
            item_id = item.get("id")
            ids.add(item_id if isinstance(item_id, str) and item_id else len(ids))
    tool_counts = {name: len(ids) for name, ids in tools.items()}
    search_count = tool_counts.get("web_search", 0)
    meta.update(
        actual_search_called=bool(search_count) if completed or search_count else None,
        codex_event_count=len(events),
        codex_web_search_event_count=search_count,
        tool_calls_actual=sum(tool_counts.values()) if completed else None,
    )
    meta["wire_trace"].update(
        started_turns=started, completed_turns=completed, completed_tool_items=tool_counts,
        reconnect_events=reconnects, https_after_websocket=https_after_websocket,
    )


class CodexCliProvider(BaseProvider):
    name = "codex_cli"

    def __init__(self, bin_path: Optional[str] = None):
        self.bin_path = bin_path or find_codex_bin()
        if not self.bin_path:
            raise LLMConfigError("Codex CLI not found")
        self.last_provider_meta: dict[str, Any] = {}

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        timeout: int = 120,
        model: Optional[str] = None,
        search_mode: Optional[str] = None,
    ) -> str:
        effort = resolve_codex_effort()
        model = _codex_model(model)
        workspace = os.environ.get("MEMAI_CODEX_WORKSPACE") or os.getcwd()
        sandbox = os.environ.get("MEMAI_CODEX_SANDBOX", "read-only")
        ignore_user_config = _env_truthy("MEMAI_CODEX_IGNORE_USER_CONFIG")
        effective_search_mode = _search_mode_for("CODEX", search_mode, default="cached")
        full_prompt = _combine_prompt(prompt, system_prompt)
        with tempfile.NamedTemporaryFile(prefix="memai-codex-", suffix=".txt", delete=False) as tmp:
            output_path = tmp.name
        cmd = [
            self.bin_path,
            "-c", f'model_reasoning_effort="{effort}"',
        ]
        if effective_search_mode == "live":
            cmd.append("--search")
        elif effective_search_mode in {"cached", "disabled"}:
            cmd.extend(["-c", f"web_search=\"{effective_search_mode}\""])
        cmd.extend([
            "exec",
            "--ephemeral",
            "--cd",
            workspace,
            "--sandbox",
            sandbox,
            "--skip-git-repo-check",
            "--color",
            "never",
            "--json",
            "--output-last-message",
            output_path,
        ])
        if model:
            cmd.extend(["--model", model])
        if ignore_user_config:
            cmd.extend(["--ignore-user-config", "--ignore-rules"])
            for feature in _CODEX_ISOLATION_FEATURES:
                cmd.extend(["--disable", feature])
        cmd.append("-")
        self.last_provider_meta = {
            "search_mode": effective_search_mode,
            "search_capability": "codex_web_search",
            "actual_search_called": None,
            "reasoning_effort": effort,
            "actual_model": None,
            "input_tokens_actual": None,
            "output_tokens_actual": None,
            "first_text_ms": None,  # subprocess.run buffers JSONL until completion
            "tool_calls_actual": None,
            "wire_trace": {
                "transport": "codex exec --json",
                "requested_model": model,
                "sandbox": sandbox,
                "ephemeral": True,
                "ignore_user_config": ignore_user_config,
                "ignore_rules": ignore_user_config,
                "disabled_features": list(_CODEX_ISOLATION_FEATURES) if ignore_user_config else [],
            },
        }
        try:
            proc = subprocess.run(
                cmd,
                input=full_prompt,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=_child_env(),
            )
            output = ""
            if os.path.exists(output_path):
                with open(output_path, "r", encoding="utf-8") as f:
                    output = f.read()
            self.last_provider_meta["wire_trace"]["exit_code"] = proc.returncode
            _observe_codex_events(_json_loads_lines(proc.stdout), self.last_provider_meta)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or output or "")[:1000]
                raise LLMCallError(f"codex_cli exit {proc.returncode}: {detail}")
            return output or proc.stdout
        except subprocess.TimeoutExpired as e:
            self.last_provider_meta["wire_trace"]["timed_out"] = True
            partial = e.stdout or ""
            if isinstance(partial, bytes):
                partial = partial.decode("utf-8", errors="replace")
            _observe_codex_events(_json_loads_lines(partial), self.last_provider_meta)
            raise LLMTimeoutError(f"codex_cli timeout after {timeout}s") from e
        finally:
            try:
                os.unlink(output_path)
            except OSError:
                pass


class OpenAICompatibleProvider(BaseProvider):
    name = "api"

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None):
        self.api_key = api_key or _api_key()
        if not self.api_key:
            raise LLMConfigError("LLM API key not configured")
        self.base_url = (base_url or _api_base_url()).rstrip("/")
        self.model = _default_model(self.base_url)
        self.last_provider_meta: dict[str, Any] = {}

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        timeout: int = 120,
        model: Optional[str] = None,
        search_mode: Optional[str] = None,
    ) -> str:
        effective_search_mode = _search_mode_for("API", search_mode, default="disabled")
        if effective_search_mode != "disabled" and "api.openai.com" in self.base_url:
            return self._generate_openai_responses(
                prompt,
                system_prompt=system_prompt,
                timeout=timeout,
                model=model,
                search_mode=effective_search_mode,
            )
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        body: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "temperature": float(os.environ.get("MEMAI_LLM_TEMPERATURE", "0.2")),
        }
        max_tokens = os.environ.get("MEMAI_LLM_MAX_TOKENS")
        if max_tokens:
            body["max_tokens"] = int(max_tokens)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if "openrouter" in self.base_url:
            headers["HTTP-Referer"] = os.environ.get("MEMAI_HTTP_REFERER", "http://localhost:8765")
            headers["X-Title"] = os.environ.get("MEMAI_APP_TITLE", "mem-ai")
            if effective_search_mode != "disabled":
                tool: dict[str, Any] = {"type": "openrouter:web_search"}
                max_results = os.environ.get("MEMAI_OPENROUTER_WEB_SEARCH_MAX_RESULTS")
                if max_results:
                    tool["parameters"] = {"max_results": int(max_results)}
                body.setdefault("tools", []).append(tool)
        self.last_provider_meta = {
            "search_mode": effective_search_mode,
            "search_capability": self._api_search_capability(effective_search_mode),
            "actual_search_called": None,
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=data,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8")
        except TimeoutError as e:
            raise LLMTimeoutError(f"api timeout after {timeout}s") from e
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:1000]
            raise LLMCallError(f"api http {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            if _is_ssl_certificate_error(e):
                raise LLMCallError(_ssl_certificate_hint(e)) from e
            raise LLMCallError(f"api url error: {e}") from e
        try:
            payload = json.loads(raw)
            message = payload["choices"][0]["message"]
            usage = payload.get("usage") or {}
            server_tool_use = usage.get("server_tool_use") or {}
            annotations = message.get("annotations") or []
            self.last_provider_meta = {
                **self.last_provider_meta,
                "actual_search_called": bool(
                    server_tool_use.get("web_search_requests") or annotations
                ) if "openrouter" in self.base_url and effective_search_mode != "disabled" else None,
                "api_web_search_requests": server_tool_use.get("web_search_requests"),
                "api_citation_count": len(annotations),
            }
            return message["content"]
        except Exception as e:
            raise LLMCallError(f"api response parse error: {str(e)} raw={raw[:500]}") from e

    def _api_search_capability(self, search_mode: str) -> str:
        if search_mode == "disabled":
            return "disabled"
        if "openrouter" in self.base_url:
            return "openrouter_server_tool"
        if "api.openai.com" in self.base_url:
            return "openai_responses_web_search"
        return "unsupported"

    def _generate_openai_responses(
        self,
        prompt: str,
        system_prompt: str = "",
        timeout: int = 120,
        model: Optional[str] = None,
        search_mode: str = "auto",
    ) -> str:
        body: dict[str, Any] = {
            "model": model or self.model,
            "input": prompt,
            "tools": [{"type": "web_search"}],
            "tool_choice": "auto",
        }
        if system_prompt:
            body["instructions"] = system_prompt
        max_tokens = os.environ.get("MEMAI_LLM_MAX_TOKENS")
        if max_tokens:
            body["max_output_tokens"] = int(max_tokens)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/responses",
            data=data,
            headers=headers,
            method="POST",
        )
        self.last_provider_meta = {
            "search_mode": search_mode,
            "search_capability": "openai_responses_web_search",
            "actual_search_called": None,
        }
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8")
        except TimeoutError as e:
            raise LLMTimeoutError(f"api responses timeout after {timeout}s") from e
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:1000]
            raise LLMCallError(f"api responses http {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            if _is_ssl_certificate_error(e):
                raise LLMCallError(_ssl_certificate_hint(e)) from e
            raise LLMCallError(f"api responses url error: {e}") from e
        try:
            payload = json.loads(raw)
            output_items = payload.get("output", []) or []
            web_search_items = [
                item for item in output_items
                if "web_search" in str(item.get("type", "")).lower()
            ]
            self.last_provider_meta = {
                **self.last_provider_meta,
                "actual_search_called": bool(web_search_items),
                "api_web_search_requests": len(web_search_items),
                "api_citation_count": len([
                    item for item in output_items
                    if _contains_key_or_value(item, "url_citation")
                ]),
            }
            return _extract_response_text(payload)
        except Exception as e:
            raise LLMCallError(f"api responses parse error: {str(e)} raw={raw[:500]}") from e


def _provider_call_meta(provider: BaseProvider, model: Optional[str] = None,
                        fallback_from: str = "") -> dict[str, Any]:
    provider_model = getattr(provider, "model", None)
    base_url = getattr(provider, "base_url", None)
    effective_model = model or provider_model or os.environ.get("MEMAI_LLM_MODEL", "")
    if provider.name == "chatgpt_plan":
        return dict(provider=provider.name, provider_config=provider.name, local_agent="none",
                    api_provider="openai", api_base_url=base_url, model=model or provider.model,
                    runtime="responses", authorization="chatgpt_oauth", reasoning_effort=provider.effort,
                    fallback_used=False, fallback_from="")
    if provider.name == "codex_cli":
        effective_model = _codex_model(model) or "default"
    elif provider.name == "claude_code":
        # 与 generate_text 的档位解析保持一致（出生证明字段须反映真实调用）
        effective_model = resolve_claude_model(model) or "cli_default"
    return {
        "provider": provider.name,
        "provider_config": os.environ.get("MEMAI_LLM_PROVIDER", "auto"),
        "local_agent": os.environ.get("MEMAI_LOCAL_AGENT", "none"),
        "api_provider": os.environ.get("MEMAI_LLM_API_PROVIDER", ""),
        "api_base_url": base_url,
        "model": effective_model,
        "fallback_used": bool(fallback_from),
        "fallback_from": fallback_from,
    }


def _provider_from_name(name: str) -> BaseProvider:
    if name == "chatgpt_plan":
        return ChatGPTPlanProvider()
    if name == "mock":
        return MockProvider()
    if name in {"api", "openai", "openai_compatible", "openrouter", "qwen", "dashscope", "bailian"}:
        return OpenAICompatibleProvider()
    if name == "claude_code":
        return ClaudeCodeProvider()
    if name == "codex_cli":
        return CodexCliProvider()
    raise LLMConfigError(f"unknown LLM provider: {name}")


def _available_local_provider_names() -> list[str]:
    # 顺序即产品定义的自动连接优先级：Claude Code → Codex（2026-07-22 拍板）
    names = []
    if _provider_enabled("claude_code", default=True) and find_claude_bin():
        names.append("claude_code")
    if _provider_enabled("codex_cli", default=True) and find_codex_bin():
        names.append("codex_cli")
    return names


def _select_provider() -> BaseProvider:
    provider = os.environ.get("MEMAI_LLM_PROVIDER", "auto").strip().lower()
    local_agent = os.environ.get("MEMAI_LOCAL_AGENT", "none").strip().lower()

    if provider != "auto":
        return _provider_from_name(provider)

    if local_agent in {"claude_code", "codex_cli"}:
        return _provider_from_name(local_agent)

    # auto：按固定优先级自动连接 Claude Code → Codex → API Key，检测到哪个用哪个。
    # 用户在配置台手动选过服务后 MEMAI_LLM_PROVIDER 为显式值，不会走到这里。
    local_providers = _available_local_provider_names()
    if local_providers:
        return _provider_from_name(local_providers[0])
    if _api_key():
        return OpenAICompatibleProvider()
    raise LLMConfigError(
        "尚未启用 AI 服务。请打开 Margin 扩展选择服务。"
        "如果已授权 ChatGPT，请确认模型并点击「保存并使用 ChatGPT 订阅」，再回到这里重新生成。"
    )


def _extract_json(text: str) -> Any:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```\s*$", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        return json.loads(match.group(0))
    raise ValueError("no JSON object found in LLM output")


# ──────────────────────────────────────────
# Usage 估算（本地 CLI 不返回真实 token，用字符近似）
# ──────────────────────────────────────────

def _count_tokens_rough(text: str) -> int:
    """粗略 token 估算：中文 ~1 char/token，英文 ~4 chars/token。
    实际是统计中文字符 + 英文 word 数。够好用于 cost 排序，不是计费精度。"""
    if not text:
        return 0
    s = str(text)
    chinese = sum(1 for ch in s if "一" <= ch <= "鿿")
    rest_chars = max(0, len(s) - chinese)
    return chinese + (rest_chars // 4)


# 大致价格（USD/百万 token）。粗略估算，仅用于成本排序。
_MODEL_PRICING = {
    "default": (3.0, 15.0),  # 兜底用 sonnet 价
    "claude-opus": (15.0, 75.0),
    "claude-sonnet": (3.0, 15.0),
    "claude-haiku": (0.80, 4.0),
    "gpt-5": (1.25, 10.0),
    "gpt-5-mini": (0.25, 2.0),
    "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.60),
}


def _estimate_usage(provider_name: str, prompt: str, system_prompt: str, content: str) -> dict:
    """返回 usage dict 合并进 last_call_meta。本地 CLI 没真实 usage 时用 estimated。"""
    in_tok = _count_tokens_rough((system_prompt or "") + "\n" + (prompt or ""))
    out_tok = _count_tokens_rough(content or "")
    total = in_tok + out_tok
    # 价格匹配：用 model 名前缀粗匹配
    model_key = "default"
    p_lower = (provider_name or "").lower()
    for k in _MODEL_PRICING:
        if k != "default" and k in p_lower:
            model_key = k
            break
    price_in, price_out = _MODEL_PRICING[model_key]
    cost = round((in_tok * price_in + out_tok * price_out) / 1_000_000, 6)
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": total,
        "prompt_tokens_est": in_tok,
        "cost_usd": cost,
        "usage_source": "estimated",  # 区分于真实 API usage
    }


@dataclass
class LLMClient:
    provider: Optional[BaseProvider] = None
    last_call_meta: dict[str, Any] = field(default_factory=dict)

    def _current_provider(self) -> BaseProvider:
        if self.provider is None:
            self.provider = _select_provider()
        return self.provider

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        timeout: int = 120,
        model: Optional[str] = None,
        search_mode: Optional[str] = None,
    ) -> str:
        primary = self._current_provider()
        if plan_grant.get() and primary.name != "chatgpt_plan":
            raise LLMConfigError("AI 服务已切换，请重新发起请求。")
        started = time.time()
        meta = _provider_call_meta(primary, model=model)
        self.last_call_meta = {**meta, "status": "running"}
        try:
            content = primary.generate_text(
                prompt,
                system_prompt=system_prompt,
                timeout=timeout,
                model=model,
                search_mode=search_mode,
            )
            usage = _estimate_usage(primary.name, prompt, system_prompt, content)
            provider_meta = getattr(primary, "last_provider_meta", {}) or {}
            self.last_call_meta = {
                **meta,
                "status": "success",
                "elapsed_s": round(time.time() - started, 3),
                **provider_meta,
                **usage,
            }
            return content
        except LLMError as primary_error:
            fallback = os.environ.get("MEMAI_LLM_FALLBACK", "api").strip().lower()
            if primary.name not in ("api", "chatgpt_plan") and fallback == "api" and _api_key():
                api_provider = OpenAICompatibleProvider()
                fallback_started = time.time()
                fallback_meta = _provider_call_meta(api_provider, model=model, fallback_from=primary.name)
                self.last_call_meta = {**fallback_meta, "status": "running"}
                try:
                    content = api_provider.generate_text(
                        prompt,
                        system_prompt=system_prompt,
                        timeout=timeout,
                        model=model,
                        search_mode=search_mode,
                    )
                    usage = _estimate_usage(api_provider.name, prompt, system_prompt, content)
                    provider_meta = getattr(api_provider, "last_provider_meta", {}) or {}
                    self.last_call_meta = {
                        **fallback_meta,
                        "status": "success",
                        "elapsed_s": round(time.time() - fallback_started, 3),
                        **provider_meta,
                        **usage,
                    }
                    return content
                except LLMError as fallback_error:
                    self.last_call_meta = {
                        **fallback_meta,
                        "status": "error",
                        "elapsed_s": round(time.time() - fallback_started, 3),
                        **(getattr(api_provider, "last_provider_meta", {}) or {}),
                        "error": str(fallback_error)[:500],
                    }
                    raise
            self.last_call_meta = {
                **meta,
                "status": "error",
                "elapsed_s": round(time.time() - started, 3),
                **(getattr(primary, "last_provider_meta", {}) or {}),
                "error": str(primary_error)[:500],
            }
            raise

    def generate_json(
        self,
        prompt: str,
        system_prompt: str = "",
        timeout: int = 120,
        model: Optional[str] = None,
        search_mode: Optional[str] = None,
    ) -> Any:
        return _extract_json(
            self.generate_text(
                prompt,
                system_prompt=system_prompt,
                timeout=timeout,
                model=model,
                search_mode=search_mode,
            )
        )

    def provider_name(self) -> str:
        return self._current_provider().name


def get_llm_client() -> LLMClient:
    return LLMClient()


def get_llm_status() -> dict[str, Any]:
    claude_bin = find_claude_bin()
    codex_bin = find_codex_bin()
    status: dict[str, Any] = {
        "provider_config": os.environ.get("MEMAI_LLM_PROVIDER", "auto"),
        "local_agent": os.environ.get("MEMAI_LOCAL_AGENT", "none"),
        "api_provider": os.environ.get("MEMAI_LLM_API_PROVIDER", ""),
        "api_model": os.environ.get("MEMAI_LLM_MODEL", ""),
        "api_key_configured": bool(_api_key()),
        "api_base_url": _api_base_url() if _api_key() else None,
        "claude_base_url": _claude_base_url(),
        "claude_base_url_configured": bool(_claude_base_url()),
        "web_search": {
            "global": os.environ.get("MEMAI_WEB_SEARCH", ""),
            "claude": os.environ.get("MEMAI_CLAUDE_WEB_SEARCH", "auto"),
            "codex": os.environ.get("MEMAI_CODEX_WEB_SEARCH", "cached"),
            "api": os.environ.get("MEMAI_API_WEB_SEARCH", "disabled"),
        },
        "claude_code": {"available": bool(claude_bin), "bin": claude_bin},
        "codex_cli": {
            "available": bool(codex_bin),
            "bin": codex_bin,
            "sandbox": os.environ.get("MEMAI_CODEX_SANDBOX", "read-only"),
        },
        "available_local_providers": _available_local_provider_names(),
        "selected_provider": None,
        "error": None,
    }
    try:
        status["selected_provider"] = _select_provider().name
        if status["selected_provider"] == "chatgpt_plan":
            import chatgpt_plan
            status.update(api_provider="openai", api_model=os.getenv("MEMAI_CHATGPT_MODEL", ""),
                          api_base_url=chatgpt_plan.http.API, local_agent="none")
            status["error"] = chatgpt_plan.readiness()
    except Exception as e:
        status["error"] = str(e)
    return status
