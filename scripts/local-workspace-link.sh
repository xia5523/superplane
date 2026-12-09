#!/usr/bin/env bash
set -euo pipefail

checkout_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python3 - "$checkout_dir/.env" <<'PY'
from hashlib import sha256
import os
from pathlib import Path
import secrets
import sys
import time

env_file = Path(sys.argv[1])
settings = {}
if env_file.is_file():
    settings = dict(line.split("=", 1) for line in env_file.read_text().splitlines()
                    if "=" in line and not line.startswith("#"))

base_url = os.environ.get("BASE_URL", settings.get("BASE_URL", "http://127.0.0.1:8000"))
socket_path = os.environ.get("SUPERPLANE_LOCAL_CODEX_SOCKET", settings.get("SUPERPLANE_LOCAL_CODEX_SOCKET"))
if not socket_path or not Path(socket_path).is_absolute():
    sys.exit("Set the local Codex socket before creating a sign-in link.")

directory = Path(socket_path).parent
if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
    sys.exit("Set mode 0700 on the local Codex socket directory.")

now = time.time()
for entry in directory.glob("workspace-link-*"):
    try:
        if now - entry.stat().st_mtime > 30 * 60:
            entry.unlink(missing_ok=True)
    except FileNotFoundError:
        pass

token = secrets.token_bytes(32)
entry = directory / ("workspace-link-" + sha256(token).hexdigest())
descriptor = os.open(entry, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.close(descriptor)
print(f"{base_url.rstrip('/')}/auth/local-workspace#{token.hex()}")
PY
