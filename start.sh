#!/bin/bash
# 工作台一键启动脚本
# 用法：bash start.sh

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
BACKEND_DIR="$REPO_DIR/backend"
CONFIG_FILE="$HOME/.kb_config"

if [ "${1:-}" = "--install-login-item" ] || [ "${1:-}" = "--enable-auto-start" ]; then
  "$REPO_DIR/scripts/install-launch-agent"
  exit $?
fi

# A manual restart must not race the active login supervisor.
if [ "${1:-}" != "--supervise" ] && [ "$(uname -s)" = Darwin ] &&
   [ -f "$HOME/Library/LaunchAgents/com.memai.knowledge-base.plist" ] &&
   launchctl print "gui/$(id -u)/com.memai.knowledge-base" 2>/dev/null | grep -q -- '--supervise'; then
  if launchctl print "gui/$(id -u)/com.memai.knowledge-base" 2>/dev/null | grep -Fq -- "$REPO_DIR/start.sh"; then
    launchctl kickstart -k "gui/$(id -u)/com.memai.knowledge-base"
    exit $?
  fi
  echo "另一个 Margin 安装正在运行，请先从原安装目录关闭登录启动。"
  exit 1
fi

echo "=== 启动工作台 ==="

# ── 加载配置 ──────────────────────────────────────────────
if [ ! -f "$CONFIG_FILE" ]; then
  echo "✗ 未找到配置文件 $CONFIG_FILE"
  echo "  还没有完成首次安装和 AI 服务配置。"
  echo "  请先运行：bash $REPO_DIR/setup.sh"
  exit 1
fi
set -a
source "$CONFIG_FILE"
set +a

# Use the same interpreter for manual starts and login launches.
if [ -x "$REPO_DIR/.margin-venv/bin/python3" ]; then
  export PATH="$REPO_DIR/.margin-venv/bin:$PATH"
fi

export KB_DATA_DIR="${KB_DATA_DIR:-$HOME/.knowledge-base-extension}"
LOG_DIR="$KB_DATA_DIR/.logs"
echo "→ 本地记忆目录：$KB_DATA_DIR"

export KB_NOTION_TOKEN="$NOTION_TOKEN"
export KB_NOTION_DATABASE_ID="$NOTION_DATABASE_ID"
export KB_CLAUDE_BIN="${MEMAI_CLAUDE_BIN:-${CLAUDE_BIN:-}}"
export MEMAI_LLM_PROVIDER="${MEMAI_LLM_PROVIDER:-auto}"
export MEMAI_LOCAL_AGENT="${MEMAI_LOCAL_AGENT:-none}"
export MEMAI_LLM_FALLBACK="${MEMAI_LLM_FALLBACK:-fail}"
export HOME="$HOME"  # 显式传递，防止 uvicorn 子进程丢失 HOME 导致 claude 找不到认证配置
export NO_PROXY="localhost,127.0.0.1,::1,${NO_PROXY:-}"
export no_proxy="localhost,127.0.0.1,::1,${no_proxy:-}"
# RESEARCH_DIR：server.py 的文档根目录，从 ~/.kb_config 读（指向用户的私人 MD 文件目录）
export RESEARCH_DIR="${RESEARCH_DIR:-$BACKEND_DIR}"

local_curl() {
  env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY curl --noproxy "*" "$@"
}

print_llm_runtime_summary() {
  provider="${MEMAI_LLM_PROVIDER:-auto}"
  local_agent="${MEMAI_LOCAL_AGENT:-none}"
  fallback="${MEMAI_LLM_FALLBACK:-fail}"

  echo "→ 当前 AI 服务："
  case "$provider" in
    api)
      api_provider="${MEMAI_LLM_API_PROVIDER:-custom}"
      case "$api_provider" in
        qwen)
          provider_label="千问 / Qwen API"
          ;;
        openrouter)
          provider_label="OpenRouter API"
          ;;
        openai)
          provider_label="OpenAI API"
          ;;
        deepseek)
          provider_label="DeepSeek API"
          ;;
        kimi|moonshot)
          provider_label="Kimi / Moonshot API"
          ;;
        *)
          provider_label="OpenAI-compatible API"
          ;;
      esac
      echo "  服务：$provider_label"
      echo "  模型：${MEMAI_LLM_MODEL:-未设置，后端会按服务商默认值处理}"
      echo "  Base URL：${MEMAI_LLM_BASE_URL:-未设置，后端会按服务商默认值处理}"
      ;;
    chatgpt_plan)
      echo "  服务：ChatGPT 订阅（后台记忆任务暂停）"
      echo "  模型：${MEMAI_CHATGPT_MODEL:-请在扩展中选择}"
      ;;
    codex_cli)
      echo "  服务：Codex 直连"
      echo "  模型：${MEMAI_CODEX_MODEL:-Codex CLI 默认模型}"
      if [ -n "${MEMAI_CODEX_BIN:-}" ]; then
        echo "  路径：$MEMAI_CODEX_BIN"
      fi
      ;;
    claude_code)
      echo "  服务：Claude Code 直连"
      echo "  模型：${MEMAI_CLAUDE_MODEL:-Claude Code 默认模型}"
      claude_base_url="${MEMAI_CLAUDE_BASE_URL:-${ANTHROPIC_BASE_URL:-}}"
      if [ -n "$claude_base_url" ]; then
        echo "  Claude Base URL：已设置"
      fi
      if [ -n "${MEMAI_CLAUDE_BIN:-${CLAUDE_BIN:-}}" ]; then
        echo "  路径：${MEMAI_CLAUDE_BIN:-${CLAUDE_BIN:-}}"
      fi
      ;;
    auto)
      if [ "$local_agent" = "codex_cli" ]; then
        echo "  服务：自动模式（优先 Codex 直连）"
        echo "  模型：${MEMAI_CODEX_MODEL:-Codex CLI 默认模型}"
      elif [ "$local_agent" = "claude_code" ]; then
        echo "  服务：自动模式（优先 Claude Code 直连）"
        echo "  模型：${MEMAI_CLAUDE_MODEL:-Claude Code 默认模型}"
        claude_base_url="${MEMAI_CLAUDE_BASE_URL:-${ANTHROPIC_BASE_URL:-}}"
        if [ -n "$claude_base_url" ]; then
          echo "  Claude Base URL：已设置"
        fi
      elif [ -n "${MEMAI_LLM_API_KEY:-}" ] || [ -n "${OPENROUTER_API_KEY:-}" ] || [ -n "${OPENAI_API_KEY:-}" ] || [ -n "${DASHSCOPE_API_KEY:-}" ] || [ -n "${QWEN_API_KEY:-}" ] || [ -n "${BAILIAN_API_KEY:-}" ]; then
        echo "  服务：自动模式（使用已配置的 API 服务）"
        echo "  API Provider：${MEMAI_LLM_API_PROVIDER:-custom}"
        echo "  API 模型：${MEMAI_LLM_MODEL:-未设置，后端会按服务商默认值处理}"
      else
        echo "  服务：自动选择可用服务"
        echo "  提示：如果只安装了 Claude Code 或 Codex，后端会自动使用它。"
        echo "  如果启动后仍不可用，请运行：sh choose_ai_service.sh"
      fi
      ;;
    *)
      echo "  服务：$provider"
      echo "  模型：${MEMAI_LLM_MODEL:-未设置}"
      ;;
  esac

  if [ "$fallback" != "fail" ]; then
    echo "  失败回退：$fallback"
  fi
}

print_llm_runtime_summary

# Verify the owner of each listener before signaling anything. Existing
# versions start these exact Python commands from the Margin backend directory.
listener() { lsof -nP -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null | sort -u; }
process_dir() { lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p'; }
owns_process() {
  case "$1" in ""|*[!0-9]*) return 1 ;; esac
  [ "$(ps -p "$1" -o uid= 2>/dev/null | tr -d ' ')" = "$(id -u)" ]
}
margin_process() {
  local pid="$1" kind="$2" cwd cmd
  owns_process "$pid" || return 1
  cwd="$(process_dir "$pid")"
  [ -f "$cwd/agent_api.py" ] && [ -f "$cwd/worker.py" ] && [ -f "$cwd/../manifest.json" ] || return 1
  python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1])).get("name") != "Margin")' "$cwd/../manifest.json" 2>/dev/null || return 1
  cmd="$(ps -ww -p "$pid" -o command= 2>/dev/null)"
  case "$kind" in
    api) [[ "$cmd" =~ (^|/)[Pp]ython[0-9.]*[[:space:]]+-m[[:space:]]+uvicorn[[:space:]]+agent_api:app[[:space:]]+--host[[:space:]]+127\.0\.0\.1[[:space:]]+--port[[:space:]]+8766$ ]] ;;
    reader) [[ "$cmd" =~ (^|/)[Pp]ython[0-9.]*[[:space:]]+server\.py$ ]] ;;
    worker) [[ "$cmd" =~ (^|/)[Pp]ython[0-9.]*[[:space:]]+worker\.py$ ]] ;;
  esac
}
stop_listener() {
  local port="$1" pid="$2" kind="$3" attempt
  [ "$(listener "$port")" = "$pid" ] && margin_process "$pid" "$kind" || return 1
  kill "$pid" || return 1
  for attempt in {1..30}; do
    [ -z "$(listener "$port")" ] && return 0
    sleep 0.2
  done
  return 1
}

command -v lsof >/dev/null || { echo "无法识别端口占用情况：需要 lsof。"; exit 1; }
old_api="$(listener 8766)"
old_reader="$(listener 8765)"
server_mode=launch
if [ -n "$old_api" ] && ! margin_process "$old_api" api; then
  echo "8766 已被其他服务占用，未停止任何进程。请先核对占用程序。"
  exit 1
fi
if [ -n "$old_reader" ] && ! margin_process "$old_reader" reader; then
  server_mode=preserve
  echo "保留原有的 8765 阅读服务。本次更新的笔记本可从 Chrome 的 Margin 图标打开。"
fi

mkdir -p "$LOG_DIR" || exit 1
WORKER_PID_FILE="$LOG_DIR/worker.pid"
if [ -s "$WORKER_PID_FILE" ]; then
  old_worker="$(cat "$WORKER_PID_FILE")"
  if margin_process "$old_worker" worker; then
    worker_log="$(lsof -a -p "$old_worker" -d 1 -Fn 2>/dev/null | sed -n 's/^n//p')"
    if [ ! "$worker_log" -ef "$LOG_DIR/worker.log" ]; then
      echo "worker PID 对应另一个 Margin 进程，未停止任何进程。请核对本机数据目录。"
      exit 1
    fi
    kill "$old_worker" || exit 1
    for attempt in {1..30}; do
      owns_process "$old_worker" || break
      sleep 0.2
    done
    if owns_process "$old_worker"; then
      echo "旧 worker 仍在退出，请稍后重试。"
      exit 1
    fi
  fi
fi
if [ -n "$old_api" ]; then
  stop_listener 8766 "$old_api" api || { echo "未能安全释放 8766，请稍后重试。"; exit 1; }
fi
if [ -n "$old_reader" ] && [ "$server_mode" = launch ]; then
  stop_listener 8765 "$old_reader" reader || { echo "未能安全释放 8765，请稍后重试。"; exit 1; }
fi

cd "$BACKEND_DIR" || exit 1
SERVER_PID=""
if [ "$server_mode" = launch ]; then
  echo "→ 启动知识库服务器 (8765)..."
  nohup python3 server.py > "$LOG_DIR/server.log" 2>&1 &
  SERVER_PID=$!
fi

# ── 启动 Agent API（8766）─────────────────────────────────
echo "→ 启动 Agent API (8766)..."
nohup python3 -m uvicorn agent_api:app --host 127.0.0.1 --port 8766 > "$LOG_DIR/agent_api.log" 2>&1 &
AGENT_PID=$!

expected_version="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$REPO_DIR/manifest.json")" || exit 1
engine_ready() {
  local_curl -fsS --max-time 2 http://127.0.0.1:8766/health 2>/dev/null |
    python3 -c 'import json,sys; h=json.load(sys.stdin); sys.exit(h.get("status") != "ok" or h.get("backend_version") != sys.argv[1])' "$expected_version" 2>/dev/null
}
for i in {1..30}; do
  if ! owns_process "$AGENT_PID"; then break; fi
  if engine_ready && [ "$(listener 8766)" = "$AGENT_PID" ]; then break; fi
  sleep 1
done
if ! engine_ready || [ "$(listener 8766)" != "$AGENT_PID" ]; then
  echo "✗ 未能启动版本为 $expected_version 的 Margin 引擎。请查看 $LOG_DIR/agent_api.log"
  exit 1
fi

echo "→ 启动后台 worker..."
nohup python3 worker.py > "$LOG_DIR/worker.log" 2>&1 &
WORKER_PID=$!

sleep 4

# ── 验证 ──────────────────────────────────────────────────
ALL_OK=true
if [ "$server_mode" = preserve ]; then
  echo "○ 8765 继续使用已有服务。"
elif [ "$(listener 8765)" = "$SERVER_PID" ] && local_curl -fs --max-time 3 http://localhost:8765 > /dev/null; then
  echo "✓ 知识库服务器：http://localhost:8765"
else
  echo "✗ 知识库服务器启动失败，查看日志：$LOG_DIR/server.log"
  ALL_OK=false
fi

if engine_ready && [ "$(listener 8766)" = "$AGENT_PID" ]; then
  echo "✓ Agent API：http://localhost:8766"
else
  echo "✗ Agent API 启动失败，查看日志：$LOG_DIR/agent_api.log"
  ALL_OK=false
fi

if margin_process "$WORKER_PID" worker; then
  echo "✓ Worker：PID $WORKER_PID"
else
  echo "✗ Worker 启动失败，查看日志：$LOG_DIR/worker.log"
  ALL_OK=false
fi

if $ALL_OK; then
  echo ""
  printf '%s\n' "$WORKER_PID" > "$WORKER_PID_FILE.new.$$" && mv "$WORKER_PID_FILE.new.$$" "$WORKER_PID_FILE" || exit 1
  echo "工作台已就绪。"
  echo "  记忆笔记本：从 Chrome 的 Margin 图标打开。"
  if [ "$server_mode" = launch ]; then echo "  知识库：http://localhost:8765"; fi
  if [ "${1:-}" = "--supervise" ]; then
    echo "  停止并关闭登录启动：$REPO_DIR/scripts/uninstall-launch-agent"
    source "$REPO_DIR/scripts/supervise-mac.sh" || exit 1
  elif [ "$server_mode" = launch ]; then echo "  停止服务：kill $SERVER_PID $AGENT_PID $WORKER_PID"; fi
else
  exit 1
fi
