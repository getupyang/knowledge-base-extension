"""Installation-scoped telemetry leases and enrollment. No credential is stored in backups."""
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.request
from pathlib import Path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def installation_proof(data_dir, install_id):
    path = Path(data_dir) / ".margin-ingest-key"
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=data_dir, delete=False) as tmp:
            name = tmp.name
            tmp.write(secrets.token_bytes(32))
        try:
            os.link(name, path)
        except FileExistsError:
            pass
        finally:
            os.unlink(name)
    key = path.read_bytes()
    if len(key) != 32:
        raise ValueError("invalid installation key")
    return hmac.new(key, install_id.encode(), hashlib.sha256).hexdigest()


class InstallIngest:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.lock = threading.Lock()
        self.leases = {}
        self.tokens = {}
        self.http = urllib.request.build_opener(NoRedirect())

    def consent(self, install_id, since):
        with self.lock:
            if since is None:
                self.leases.pop(install_id, None)
                self.tokens.pop(install_id, None)
            else:
                self.leases[install_id] = (since, time.monotonic() + 120)

    def active(self):
        with self.lock:
            now = time.monotonic()
            for key in list(self.leases):
                if self.leases[key][1] <= now:
                    del self.leases[key]
                    self.tokens.pop(key, None)
            return {key: since for key, (since, _) in self.leases.items()}

    def invalidate(self, install_id):
        with self.lock:
            self.tokens.pop(install_id, None)

    def bearer(self, endpoint, install_id):
        with self.lock:
            cached = self.tokens.get(install_id)
        if cached and cached[1] > time.time() + 60:
            return cached[0]
        proof = installation_proof(self.data_dir, install_id)
        request = urllib.request.Request(endpoint + "/api/installations/enroll",
            data=json.dumps({"proof": proof}).encode(), headers={"Content-Type": "application/json"})
        with self.http.open(request, timeout=10) as response:
            reply = json.loads(response.read(2048))
        token, expiry = reply["token"], reply["expires_at"]
        if not isinstance(token, str) or not token.startswith("mi1.") or not isinstance(expiry, int) or expiry <= time.time():
            raise ValueError("invalid enrollment response")
        with self.lock:
            self.tokens[install_id] = (token, expiry)
        return token
