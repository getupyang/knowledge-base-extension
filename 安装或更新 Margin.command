#!/bin/bash
# Installs the tagged release in the normal engine directory. A selected
# unpacked extension keeps the same directory and Chrome storage identity.
set -euo pipefail
cd "$(dirname "$0")"
choice="$(osascript -e 'choose from list {"仅安装或更新引擎", "首次安装", "更新已有扩展"} with title "Margin" with prompt "商店版请选择「仅安装或更新引擎」。手动加载的扩展请选择对应操作。" default items {"仅安装或更新引擎"}')"
case "$choice" in
  false) exit 0 ;;
  "仅安装或更新引擎"|"首次安装"|"更新已有扩展") ;;
  *) exit 1 ;;
esac
folder=""
if [ "$choice" = "更新已有扩展" ]; then
  folder="$(osascript -e 'POSIX path of (choose folder with prompt "选择 Chrome 的扩展程序详情中显示的原 Margin 文件夹")')"
  python3 scripts/update-unpacked-extension --check "$folder"
fi
/bin/bash < install.sh
app_dir="${MARGIN_APP_DIR:-${KB_DATA_DIR:-$HOME/.knowledge-base-extension}/app}"
expected="$(python3 -c 'import json; print(json.load(open("manifest.json"))["version"])')"
ready=false
for attempt in {1..15}; do
  if curl --noproxy '*' -fsS --max-time 2 http://127.0.0.1:8766/health 2>/dev/null |
    python3 -c 'import json,sys; h=json.load(sys.stdin); sys.exit(h.get("status") != "ok" or h.get("backend_version") != sys.argv[1])' "$expected" 2>/dev/null; then
    ready=true; break
  fi
  sleep 1
done
if ! $ready; then
  echo "本地引擎尚未就绪或版本与 $expected 不符。请检查启动日志后重试。"
  exit 1
fi
if [ "$choice" = "仅安装或更新引擎" ]; then
  echo "引擎已就绪。请打开 Chrome 工具栏里的 Margin，无需重复加载扩展。"
  exit 0
elif [ -n "$folder" ]; then
  python3 scripts/update-unpacked-extension "$folder"
  echo '请在 Chrome 的扩展程序管理页重新加载原 Margin，再刷新已打开的网页。'
else
  open "$app_dir"
  echo "在 Chrome 扩展程序管理页开启开发者模式，点「加载已解压的扩展程序」，选择 ${app_dir}。"
fi
open -a 'Google Chrome' 'chrome://extensions/'
