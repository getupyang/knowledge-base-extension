"""One encrypted registration per installation. Only the OS vault holds its encryption key."""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from chatgpt_http import PlanError


def vault():
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    elif sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    else:
        from keyring.backends.SecretService import Keyring
    return Keyring()


def directory():
    return (
        Path(os.getenv("KB_DATA_DIR") or "~/.knowledge-base-extension").expanduser().resolve()
        / ".margin-siwc"
    )


@contextlib.contextmanager
def locked():
    # Serialize rotating refreshes across API processes. No plaintext fallback.
    try:
        from filelock import FileLock

        root = directory()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with FileLock(str(root / "session.lock"), timeout=65):
            yield
    except PlanError:
        raise
    except ImportError:
        raise PlanError(
            "本机引擎缺少 ChatGPT 登录组件。请在运行引擎的 Python 环境中安装 "
            "requirements.txt 中的依赖，重启引擎后重试。"
        ) from None
    except Exception:
        raise PlanError("无法访问 ChatGPT 本地会话。请检查系统钥匙串和数据目录权限。") from None


def cipher(create=False):
    from cryptography.fernet import Fernet

    account = hashlib.sha256(str(directory()).encode()).hexdigest()
    store = vault()
    key = store.get_password("Margin SIWC", account)
    if not key and create:
        key = Fernet.generate_key().decode()
        store.set_password("Margin SIWC", account, key)
    if not key:
        raise PlanError("系统钥匙串中缺少 Margin 密钥，请检查本机登录环境。")
    return Fernet(key.encode())


def read():
    path = directory() / "session"
    return json.loads(cipher().decrypt(path.read_bytes())) if path.exists() else {}


def save(record):
    path = directory() / "session"
    data = cipher(create=not path.exists()).encrypt(json.dumps(record).encode())
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)
