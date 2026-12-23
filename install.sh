#!/bin/bash
# Margin 一条命令安装（macOS）
#
#   curl -fsSL https://raw.githubusercontent.com/getupyang/knowledge-base-extension/main/install.sh | bash
#
# 幂等：重复运行 = 更新代码 + 重启服务。
# 承诺：不触碰已有批注数据（~/.knowledge-base-extension 下的 db/记忆），
#       不修改用户的 claude / codex 安装与登录状态，只读取路径做探活。
# 自测：MARGIN_INSTALL_DRY_RUN=1 bash install.sh  （只做检测与计划输出，不写配置、不启动服务）

set -u

DRY_RUN="${MARGIN_INSTALL_DRY_RUN:-0}"
REPO_URL="https://github.com/getupyang/knowledge-base-extension.git"
# 本脚本所属版本（1.4 版本化协议）：装的代码 = 本 tag 的代码，不追 main。
# 发布流程：打新 tag 前更新此值与 src/common/release-pin.js 保持一致。
INSTALL_REF="${MARGIN_INSTALL_REF:-v1.0.1}"
DATA_DIR="${KB_DATA_DIR:-$HOME/.knowledge-base-extension}"
APP_DIR="${MARGIN_APP_DIR:-$DATA_DIR/app}"
CONFIG_FILE="$HOME/.kb_config"

say()  { printf '%s\n' "$*"; }
ok()   { printf '  ✓ %s\n' "$*"; }
warn() { printf '  ⚠ %s\n' "$*"; }
die()  { printf '  ✗ %s\n' "$*" >&2; exit 1; }

say "=== Margin 安装 ==="

# ── 平台与基础依赖 ────────────────────────────────────────
case "$(uname -s)" in
  Darwin) ;;
  MINGW*|MSYS*|CYGWIN*)
    die "Windows 请按仓库 WINDOWS.md 的步骤安装（PowerShell 运行 setup.ps1）。" ;;
  *)
    die "目前一条命令安装只支持 macOS；Linux 支持在计划中。" ;;
esac

command -v git >/dev/null 2>&1 || die "缺少 git。请先运行：xcode-select --install"
command -v python3 >/dev/null 2>&1 || die "缺少 python3。请先运行：xcode-select --install"
ok "git / python3 可用"

# Protect a development checkout already serving the normal Margin ports.
check_release_target() {
  local dir="$1" branch
  [ -d "$dir" ] || return 0
  # ChatGPT support ships in stable releases. Identify development checkouts by branch.
  branch="$(git -C "$dir" symbolic-ref --quiet --short HEAD 2>/dev/null)" || return 0
  case "$branch" in
    feat/*|feature/*|research/*|codex/*|experiment/*)
      die "检测到开发分支 ${branch}。请等实验结束并停止该版本，再更新正式版。"
      ;;
  esac
}
SCRIPT_SRC="${BASH_SOURCE[0]:-}"
if [ "$DRY_RUN" != "1" ]; then
  command -v lsof >/dev/null || die "需要 lsof 才能安全识别现有服务。"
  active_pid="$(lsof -nP -tiTCP:8766 -sTCP:LISTEN 2>/dev/null | sort -u)"
  if [[ "$INSTALL_REF" == v[0-9]* ]]; then
    check_release_target "$APP_DIR"
    if [ -n "$SCRIPT_SRC" ] && [ -f "$(dirname "$SCRIPT_SRC")/manifest.json" ]; then
      check_release_target "$(dirname "$SCRIPT_SRC")"
    fi
  fi
  if [ -n "$active_pid" ]; then
    case "$active_pid" in *[!0-9]*) die "8766 有多个监听进程，未修改安装。" ;; esac
    active_dir="$(lsof -a -p "$active_pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')"
    if [[ "$INSTALL_REF" == v[0-9]* ]]; then check_release_target "$active_dir"; fi
    cmd="$(ps -ww -p "$active_pid" -o command= 2>/dev/null)"
    if [ "$(ps -p "$active_pid" -o uid= 2>/dev/null | tr -d ' ')" != "$(id -u)" ] ||
       [ ! -f "$active_dir/agent_api.py" ] || [ ! -f "$active_dir/worker.py" ] ||
       ! python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1])).get("name") != "Margin")' "$active_dir/../manifest.json" 2>/dev/null ||
       ! [[ "$cmd" =~ (^|/)[Pp]ython[0-9.]*[[:space:]]+-m[[:space:]]+uvicorn[[:space:]]+agent_api:app[[:space:]]+--host[[:space:]]+127\.0\.0\.1[[:space:]]+--port[[:space:]]+8766$ ]]; then
      die "8766 已被其他服务占用，未修改安装或停止进程。"
    fi
  fi
fi

# ── 获取或更新代码 ────────────────────────────────────────
# 若从本地仓库内运行（开发者/已 clone 用户），就地使用；否则 clone 到数据目录下的 app/
if [ -n "$SCRIPT_SRC" ] && [ -f "$(dirname "$SCRIPT_SRC")/manifest.json" ]; then
  APP_DIR="$(cd "$(dirname "$SCRIPT_SRC")" && pwd)"
  ok "使用本地仓库：$APP_DIR"
elif [ -d "$APP_DIR/.git" ]; then
  if [ "$DRY_RUN" = "1" ]; then
    ok "dry-run：将更新 ${APP_DIR} 到 ${INSTALL_REF}"
  else
    say "→ 更新代码到 ${INSTALL_REF}：$APP_DIR"
    if git -C "$APP_DIR" fetch --depth 1 origin "refs/tags/${INSTALL_REF}:refs/tags/${INSTALL_REF}" 2>/dev/null \
       && git -C "$APP_DIR" checkout -q "$INSTALL_REF"; then
      ok "代码已固定在 ${INSTALL_REF}"
    else
      die "更新到 ${INSTALL_REF} 失败。请先核对本机修改或网络，再试一次。"
    fi
  fi
else
  if [ "$DRY_RUN" = "1" ]; then
    ok "dry-run：将 clone $REPO_URL@${INSTALL_REF} 到 $APP_DIR"
  else
    say "→ 下载代码（${INSTALL_REF}）到 $APP_DIR"
    mkdir -p "$(dirname "$APP_DIR")"
    git clone --depth 1 --branch "$INSTALL_REF" "$REPO_URL" "$APP_DIR" || die "下载失败，请检查网络后重试"
  fi
fi

# ── Python 依赖 ───────────────────────────────────────────
if [ "$DRY_RUN" = "1" ]; then
  ok "dry-run：将安装 Python 依赖（fastapi/uvicorn/pydantic/markdown）"
elif [ -f "$APP_DIR/requirements.txt" ]; then
  say "→ 安装 Python 依赖..."
  # Finder and launchd may have a different PATH from the user's shell.
  py=""
  for candidate in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
    if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
      py="$candidate"
      break
    fi
  done
  [ -n "$py" ] || die "请先安装 Python 3.11 或更高版本，再运行安装器。"
  "$py" -m venv "$APP_DIR/.margin-venv" || die "无法创建 Margin 的 Python 环境。"
  "$APP_DIR/.margin-venv/bin/python3" -m pip install -q -r "$APP_DIR/requirements.txt" \
    || die "Python 依赖安装失败。请检查网络和 Python 安装后重试。"
  ok "Python 依赖就绪"
fi

# ── AI 供能发现（探活验证，不信任任何固定路径）──────────────
# 原则：候选必须实际跑通 --version 才算可用；"文件存在"不等于"可用"。
probe_bin() {
  [ -n "${1:-}" ] && [ -x "$1" ] && "$1" --version >/dev/null 2>&1
}

discover_bin() {
  # $1 = 命令名（claude / codex）。输出第一个探活通过的绝对路径。
  name="$1"
  from_shell=""
  if [ -n "${SHELL:-}" ]; then
    from_shell="$("$SHELL" -l -c "command -v $name" 2>/dev/null | tail -1)"
  fi
  # ChatGPT 桌面版内嵌完整的 codex CLI（与 App 共用登录态），很多用户只有它、没有独立 CLI
  app_bundled=""
  if [ "$name" = "codex" ]; then
    app_bundled="/Applications/ChatGPT.app/Contents/Resources/codex"
  fi
  for cand in \
    "$from_shell" \
    "$HOME/.npm-global/bin/$name" \
    "/opt/homebrew/bin/$name" \
    "/usr/local/bin/$name" \
    "$HOME/.local/bin/$name" \
    "$HOME/.volta/bin/$name" \
    "$HOME/.bun/bin/$name" \
    "$app_bundled"; do
    if probe_bin "$cand"; then
      printf '%s' "$cand"
      return 0
    fi
  done
  return 1
}

say "→ 检测本机 AI（Claude Code / Codex）..."
CLAUDE_FOUND="$(discover_bin claude || true)"
CODEX_FOUND="$(discover_bin codex || true)"
[ -n "$CLAUDE_FOUND" ] && ok "Claude Code：$CLAUDE_FOUND" || warn "未检测到可用的 Claude Code"
[ -n "$CODEX_FOUND" ] && ok "Codex：$CODEX_FOUND" || warn "未检测到可用的 Codex CLI"
if [ -z "$CLAUDE_FOUND" ] && [ -z "$CODEX_FOUND" ]; then
  warn "两者都没有也没关系：装完后在浏览器 Margin 图标里粘贴一个 API Key 即可使用 AI"
fi

# ── 写配置（只补缺与修坏，不覆盖用户已有的有效配置）──────────
upsert_config() {
  # $1=key $2=value：已有该 key 则原地替换，否则追加
  key="$1"; value="$2"
  if grep -q "^${key}=" "$CONFIG_FILE" 2>/dev/null; then
    sed -i '' "s|^${key}=.*|${key}=${value}|" "$CONFIG_FILE"
  else
    printf '%s=%s\n' "$key" "$value" >> "$CONFIG_FILE"
  fi
}

config_value() {
  grep "^${1}=" "$CONFIG_FILE" 2>/dev/null | tail -1 | cut -d= -f2-
}

if [ "$DRY_RUN" = "1" ]; then
  ok "dry-run：将按检测结果写 ${CONFIG_FILE} （只补缺失项，修复探活失败的路径）"
else
  if [ ! -f "$CONFIG_FILE" ]; then
    say "→ 生成配置 $CONFIG_FILE"
    {
      echo "# Margin 本地服务配置（install.sh 生成，可用浏览器里的 Margin 图标修改 AI 服务）"
      echo "KB_DATA_DIR=$DATA_DIR"
      echo "MEMAI_LLM_PROVIDER=auto"
      echo "MEMAI_LLM_FALLBACK=fail"
    } > "$CONFIG_FILE"
    if [ -n "$CLAUDE_FOUND" ]; then
      upsert_config MEMAI_LOCAL_AGENT claude_code
    elif [ -n "$CODEX_FOUND" ]; then
      upsert_config MEMAI_LOCAL_AGENT codex_cli
    fi
  fi
  # 无论新旧配置：补齐/修复探活验证过的二进制路径
  if [ -n "$CLAUDE_FOUND" ]; then
    existing="$(config_value MEMAI_CLAUDE_BIN)"
    if ! probe_bin "$existing"; then
      upsert_config MEMAI_CLAUDE_BIN "$CLAUDE_FOUND"
      upsert_config CLAUDE_BIN "$CLAUDE_FOUND"
    fi
  fi
  if [ -n "$CODEX_FOUND" ]; then
    existing="$(config_value MEMAI_CODEX_BIN)"
    if ! probe_bin "$existing"; then
      upsert_config MEMAI_CODEX_BIN "$CODEX_FOUND"
    fi
  fi
  # 认证强制开关（认证协议 §3，2026-08-17 落地）：新装/未设置过 → 默认开启。
  # 用户显式设置过（含 off）则尊重不动。token 由引擎首启自动生成（协议 §1）。
  if [ -z "$(config_value MEMAI_REQUIRE_TOKEN)" ]; then
    upsert_config MEMAI_REQUIRE_TOKEN on
    ok "已开启插件配对认证（MEMAI_REQUIRE_TOKEN=on）"
  fi
  ok "配置就绪：$CONFIG_FILE"
fi

# ── 启动服务 + 注册开机自启 ────────────────────────────────
if [ "$DRY_RUN" = "1" ]; then
  ok "dry-run：将运行 start.sh 启动服务并注册开机自启（launchd）"
  say ""
  say "dry-run 完成，没有改动任何东西。"
  exit 0
fi

# start.sh only publishes a worker PID after checking the newly spawned
# engine, worker and reader. Waiting for the PID change also covers an update
# that reinstalls the same version while the previous engine still responds.
runtime_data="$(set +u; source "$CONFIG_FILE"; printf '%s' "${KB_DATA_DIR:-$HOME/.knowledge-base-extension}")"
worker_file="$runtime_data/.logs/worker.pid"
previous_worker="$(cat "$worker_file" 2>/dev/null || true)"
expected="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$APP_DIR/manifest.json")" || die "无法读取安装版本。"
say "→ 启动 Margin 并注册开机自动启动..."
if [ -f "$runtime_data/.login-disabled" ]; then
  say "→ 保留已关闭的登录启动设置，仅启动本次服务。"
  bash "$APP_DIR/start.sh" || die "服务启动失败。"
elif ! "$APP_DIR/scripts/install-launch-agent" --automatic; then
  warn "自启注册失败，改为手动启动本次服务。"
  bash "$APP_DIR/start.sh" || die "服务启动失败。日志：$runtime_data/.logs/"
fi
ready=false
for attempt in {1..60}; do
  current="$(cat "$worker_file" 2>/dev/null || true)"
  case "$current" in ""|*[!0-9]*) ;; *)
    if [ "$current" != "$previous_worker" ] && kill -0 "$current" 2>/dev/null &&
       curl --noproxy '*' -fsS --max-time 2 http://127.0.0.1:8766/health 2>/dev/null |
         python3 -c 'import json,os,sys; h=json.load(sys.stdin); sys.exit(h.get("status") != "ok" or h.get("backend_version") != sys.argv[1] or os.path.realpath(h.get("data_dir","")) != os.path.realpath(sys.argv[2]))' "$expected" "$runtime_data" 2>/dev/null; then
      ready=true; break
    fi ;;
  esac
  sleep 1
done
$ready || die "未能确认新版引擎和 worker 已启动，未完成更新。日志：$runtime_data/.logs/"
ok "引擎版本 $expected 和后台 worker 已就绪。"
if [ -f "$runtime_data/.logs/launch-agent.out.log" ] && tail -20 "$runtime_data/.logs/launch-agent.out.log" | grep -q "○ 8765 继续使用已有服务"; then
  say "已保留原有 8765 阅读服务，请从 Chrome 的 Margin 图标打开新版笔记本。"
fi

say ""
say "=== 安装完成 ==="
say "回到 Chrome，点击工具栏的 Margin 图标——看到绿色状态即可开始使用。"
say "（还没装插件？在 chrome://extensions 开启开发者模式，选择「加载已解压的扩展程序」。）"
say "数据都在本机：$DATA_DIR"
