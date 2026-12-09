"""Authorize one local Margin Lab installation through the product OAuth flow."""

import argparse
import json
import os
from pathlib import Path
import sys
import time
import webbrowser

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1:8765"
MARKER = ".margin-lab-installation"


def private_dir(raw):
    path = Path(raw).expanduser().resolve()
    if path.is_relative_to(ROOT) or git_directory(path):
        raise ValueError("Use a private directory outside a Git worktree.")
    path.mkdir(mode=0o700, exist_ok=True)
    if path.stat().st_mode & 0o077:
        raise ValueError("The private directory must have mode 0700.")
    return path


def git_directory(path):
    return any((parent / ".git").exists() for parent in (path, *path.parents))


def bind_store(path):
    path = path.resolve()
    if not (path / MARKER).is_file() or git_directory(path) or path.stat().st_mode & 0o077:
        raise ValueError("Use a dedicated installation initialized by auth.py.")
    store_root = path / ".margin-siwc"
    if store_root.is_symlink() or any((store_root / name).is_symlink() for name in ("session", "session.lock")):
        raise ValueError("The Lab authorization store must stay within its installation.")
    sys.path.insert(0, str(ROOT / "backend"))
    import chatgpt_plan
    import chatgpt_store

    # Same vault and session binding as the product. Trials use a separate KB_DATA_DIR.
    chatgpt_store.directory = lambda: store_root
    return chatgpt_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["login", "models", "logout"])
    parser.add_argument("installation")
    args = parser.parse_args()
    os.umask(0o077)
    installation = private_dir(args.installation)
    marker = installation / MARKER
    if args.action == "login" and not marker.exists():
        if any(installation.iterdir()):
            parser.error("Start with an empty directory for the Lab installation.")
        marker.touch()
    plan = bind_store(installation)
    if args.action == "logout":
        plan.manage(ORIGIN, "logout")
        print(plan.status(ORIGIN)["message"])
        return
    if args.action == "login" and not plan.status(ORIGIN)["enabled"]:
        if not webbrowser.open(plan.start(ORIGIN)):
            raise SystemExit("The system browser could not open the official authorization page.")
        print("等待你在系统浏览器完成 Margin 的官方授权。", flush=True)
        while True:
            status = plan.status(ORIGIN)
            if status["enabled"] or not status["pending"]:
                break
            time.sleep(0.5)
        if not status["enabled"]:
            raise SystemExit(status["message"] or "授权没有完成。")
    print(json.dumps(plan.models(ORIGIN), ensure_ascii=False))


if __name__ == "__main__":
    main()
