"""Synthetic Mac updater checks. All network, process and launchd operations are mocked."""
import json
import os
import plistlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


class ReleaseProcessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "home"
        self.pkg = self.base / "release"
        self.bin = self.base / "bin"
        self.state = self.base / "state"
        self.data = self.home / "data"
        for fs in (self.home, self.pkg / "backend", self.pkg / "scripts", self.bin, self.state, self.data / ".logs"):
            fs.mkdir(parents=True, exist_ok=True)
        for fs in ("start.sh", "install.sh", "安装或更新 Margin.command", "scripts/install-launch-agent"):
            shutil.copy2(ROOT / fs, self.pkg / fs)
        (self.pkg / "manifest.json").write_text(json.dumps({"name": "Margin", "version": "0.4.2"}))
        for name in ("worker.py", "agent_api.py", "server.py"):
            (self.pkg / "backend" / name).touch()
        (self.home / ".kb_config").write_text(f"KB_DATA_DIR='{self.data}'\nMEMAI_REQUIRE_TOKEN=on\n")
        self.env = dict(HOME=str(self.home), PATH=str(self.bin) + ":/usr/bin:/bin:/usr/sbin:/sbin",
                        S=str(self.state), PKG=str(self.pkg), DATA=str(self.data),
                        SHELL=str(self.bin / "probe-shell"), BASH_ENV=str(self.base / "env"))
        # Never send signals to real processes, even if a guard regresses.
        (self.base / "env").write_text('kill() { echo "$*" >> "$S/signals"; [ "$1" = -0 ] || touch "$S/stopped.$1"; }\n')
        self.tool("uname", 'echo Darwin')
        self.tool("probe-shell", 'echo "$HOME/fake-cli"')
        self.executable(self.home / "fake-cli", "exit 0")
        self.tool("sleep", '/bin/sleep 0.025')
        self.tool("git", 'echo "$*" >> "$S/git"; [ -f "$S/branch" ] && cat "$S/branch" || exit 1')
        self.tool("curl", '''echo "$*" >> "$S/curl"
if [ -f "$S/fail_first" ]; then mv "$S/fail_first" "$S/failed"; exit 22; fi
echo "{\\"status\\":\\"ok\\",\\"backend_version\\":\\"0.4.2\\",\\"data_dir\\":\\"$DATA\\"}"''')
        self.tool("ps", '''case "$*" in
  *uid=) /usr/bin/id -u ;;
  *command=)
    case "$*" in
      *" -p 10001 "*) echo /usr/bin/python3 unrelated.py ;;
      *" -p 10002 "*) echo /usr/bin/python3 other-worker.py ;;
      *" -p 10005 "*) echo /usr/bin/python3 worker.py ;;
      *" -p 10003 "*) echo /usr/bin/python3 -m uvicorn agent_api:app --host 127.0.0.1 --port 8766 ;;
      *) echo /usr/bin/python3 worker.py ;;
    esac ;;
esac''')
        self.tool("lsof", '''echo "$*" >> "$S/lsof"
case "$*" in
  *LISTEN*) case "$*" in *8765*) port=8765 ;; *8766*) port=8766 ;; esac
    if [ -f "$S/new.$port" ]; then cat "$S/new.$port"; elif [ -f "$S/old.$port" ]; then
      p=$(cat "$S/old.$port"); [ -e "$S/stopped.$p" ] || echo "$p"; fi ;;
  *"-d cwd"*) echo "n$PKG/backend" ;;
  *"-d 1"*) echo "n$S/other-worker.log" ;;
  *) echo FORBIDDEN >> "$S/unsafe"; exit 1 ;;
esac''')
        self.tool("nohup", '''echo "$*" >> "$S/spawn"
case "$*" in *uvicorn*) echo $$ > "$S/new.8766" ;; *server.py*) echo $$ > "$S/new.8765" ;; esac''')
        self.tool("launchctl", 'echo "$*" >> "$S/launchctl"')
        self.tool("osascript", 'echo 首次安装')
        self.tool("open", 'echo "$*" >> "$S/open"')
        self.tool("plutil", 'exit 0')

    def executable(self, path, script):
        path.write_text("#!/bin/bash\n" + script + "\n")
        path.chmod(0o700)

    def tool(self, name, script):
        self.executable(self.bin / name, script)

    def run_script(self, name, **kwargs):
        return subprocess.run(["/bin/bash", str(self.pkg / name)], cwd=self.pkg, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=12, **kwargs)

    def put(self, name, value):
        (self.state / name).write_text(str(value))

    def read(self, name):
        f = self.state / name
        return f.read_text() if f.exists() else ""

    def test_unknown_engine_refused_before_signals_or_install_changes(self):
        self.put("old.8766", 10001)
        for name in ["start.sh", "install.sh"]:
            result = self.run_script(name)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("8766", result.stdout)
        self.assertFalse(self.read("spawn") or self.read("signals") or self.read("unsafe"))
        self.assertNotIn("clone", self.read("git"))
        self.assertFalse((self.state / "launchctl").exists())

    def test_experiment_refused_before_install_changes(self):
        (self.pkg / "backend/chatgpt_plan.py").touch()
        self.put("branch", "feat/chatgpt-plan-auth")
        result = self.run_script("install.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("实验", result.stdout)
        self.assertFalse(self.read("spawn") or self.read("signals") or self.read("launchctl"))
        self.assertNotIn("clone", self.read("git"))

    def test_stale_pid_and_historical_reader_survive_recognized_engine_restart(self):
        self.put("old.8765", 10001)
        self.put("old.8766", 10003)
        (self.data / ".logs/worker.pid").write_text("10002")
        self.put("fail_first", "")
        result = self.run_script("start.sh")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("保留原有", result.stdout)
        self.assertTrue((self.state / "failed").exists())
        self.assertEqual(self.read("signals").splitlines(), ["10003"])
        self.assertNotIn("server.py", self.read("spawn"))
        self.assertIn("worker.py", self.read("spawn"))
        self.assertFalse(self.read("unsafe"))
        self.assertNotEqual((self.data / ".logs/worker.pid").read_text().strip(), "10002")

    def test_worker_belonging_to_other_data_dir_is_never_stopped(self):
        self.put("old.8766", 10003)
        (self.data / ".logs/worker.pid").write_text("10005")
        result = self.run_script("start.sh")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("另一个 Margin", result.stdout)
        self.assertFalse(self.read("spawn") or self.read("signals"))

    def test_run_at_load_registers_once(self):
        result = self.run_script("scripts/install-launch-agent")
        self.assertEqual(result.returncode, 0, result.stdout)
        calls = [line.split()[0] for line in self.read("launchctl").splitlines()]
        self.assertEqual(calls, ["bootout", "bootstrap"])
        plist = self.home / "Library/LaunchAgents/com.memai.knowledge-base.plist"
        job = plistlib.loads(plist.read_bytes())
        self.assertTrue(job["RunAtLoad"] and job["KeepAlive"])
        self.assertGreaterEqual(job["ThrottleInterval"], 15)
        self.assertFalse(job.get("AbandonProcessGroup"))
        self.assertEqual(job["ProgramArguments"][-1], "--supervise")

    def test_update_preserves_login_opt_out(self):
        (self.data / ".login-disabled").touch()
        self.executable(self.pkg / "start.sh", 'echo 10004 > "$DATA/.logs/worker.pid"')
        result = self.run_script("install.sh")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertFalse(self.read("launchctl"))
        self.assertTrue((self.data / ".login-disabled").exists())

    def test_stable_installer_with_chatgpt_waits_for_new_worker_and_health(self):
        (self.pkg / "backend/chatgpt_plan.py").touch()
        (self.data / ".logs/worker.pid").write_text("10002")
        self.executable(self.pkg / "scripts/install-launch-agent",
                        'echo register >> "$S/register"; echo 10004 > "$DATA/.logs/worker.pid"')
        self.executable(self.pkg / "start.sh", 'echo duplicate >> "$S/spawn"; exit 1')
        self.put("fail_first", "")
        result = self.run_script("install.sh")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("worker 已就绪", result.stdout)
        self.assertTrue((self.state / "failed").exists())
        self.assertEqual(self.read("register").splitlines(), ["register"])
        self.assertFalse(self.read("spawn"))

    def test_installer_uses_private_environment_for_dependencies(self):
        (self.pkg / "requirements.txt").touch()
        self.tool("python3", """if [ "$1 $2" = "-m venv" ]; then
  mkdir -p "$3/bin"
  cp "$0" "$3/bin/python3"
  exit 0
fi
if [ "$1 $2" = "-m pip" ]; then echo "$0" > "$S/pip"; exit 0; fi
if [[ "$2" == *sys.version_info* ]]; then exit 0; fi
exec /usr/bin/python3 "$@"
""")
        self.executable(self.pkg / "scripts/install-launch-agent", 'echo 10004 > "$DATA/.logs/worker.pid"')
        result = self.run_script("install.sh")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.read("pip").strip(), str(self.pkg / ".margin-venv/bin/python3"))

    def test_same_version_old_worker_is_not_success(self):
        (self.data / ".logs/worker.pid").write_text("10002")
        self.executable(self.pkg / "scripts/install-launch-agent", "exit 0")
        result = self.run_script("install.sh")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("未完成更新", result.stdout)

    def test_store_install_skips_unpacked_extension(self):
        self.tool("osascript", 'echo 仅安装或更新引擎')
        (self.pkg / "install.sh").write_text("exit 0\n")
        result = self.run_script("安装或更新 Margin.command")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("无需重复加载扩展", result.stdout)
        self.assertFalse(self.read("open"))

    def test_cancel_before_install(self):
        self.tool("osascript", "echo false")
        (self.pkg / "install.sh").write_text("exit 1\n")
        self.assertEqual(self.run_script("安装或更新 Margin.command").returncode, 0)
        self.assertFalse(self.read("open") or self.read("curl"))

    def test_finder_updater_retries_until_release_responds(self):
        (self.pkg / "install.sh").write_text("exit 0\n")
        self.put("fail_first", "")
        result = self.run_script("安装或更新 Margin.command")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue((self.state / "failed").exists())
        self.assertIn("chrome://extensions/", self.read("open"))


if __name__ == "__main__":
    unittest.main()
