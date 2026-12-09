#!/usr/bin/env python3
"""Run the host's Codex CLI for a development instance over a Unix socket."""

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import signal
import socketserver
import stat
import subprocess
import tempfile
import threading
import time
from uuid import UUID

MAX_REQUEST = 128 * 1024
MAX_OUTPUT = 48 * 1024
RUN_TIMEOUT = 240
RESULT_TTL = 900


@dataclass
class CodexRun:
    cancel: threading.Event = field(default_factory=threading.Event)
    result: dict | None = None
    finished_at: float = 0


class CodexBridge(socketserver.ThreadingUnixStreamServer):
    def __init__(self, socket_path, repository):
        super().__init__(socket_path, CodexRequest)
        self.repository = repository
        self.runs = {}
        self.lock = threading.Lock()
        self.active_run = None

    def dispatch(self, operation, execution_id, prompt):
        with self.lock:
            expiry = time.monotonic() - RESULT_TTL
            self.runs = {
                key: run for key, run in self.runs.items()
                if run.result is None or run.finished_at > expiry
            }
            run = self.runs.get(execution_id)
            if operation == "cancel":
                if run:
                    run.cancel.set()
                return {}
            if run:
                return run.result if run.result is not None else {"pending": True}
            if operation != "start":
                return {"error": "Local Codex run was not found."}
            if self.active_run is not None:
                return {"error": "Local Codex is running another prompt."}
            run = CodexRun()
            self.runs[execution_id] = run
            self.active_run = run
            threading.Thread(target=self.run, args=(run, prompt), daemon=True).start()
            return {"pending": True}

    def run(self, run, prompt):
        result = run_codex(self.repository, prompt, run.cancel)
        with self.lock:
            run.result = result
            run.finished_at = time.monotonic()
            self.active_run = None

    def cancel_active_run(self):
        with self.lock:
            if self.active_run is not None:
                self.active_run.cancel.set()


class CodexRequest(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(5)
        try:
            request = self.rfile.readline(MAX_REQUEST + 1)
            response = self.dispatch_request(request)
            self.wfile.write((json.dumps(response, ensure_ascii=False) + "\n").encode())
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return

    def dispatch_request(self, request):
        if len(request) > MAX_REQUEST:
            return {"error": "Codex request exceeds the size limit."}
        try:
            payload = json.loads(request)
            if not isinstance(payload, dict) or payload.keys() - {"operation", "executionId", "prompt"}:
                raise ValueError("Invalid request fields")
            operation = payload["operation"]
            execution_id = str(UUID(payload["executionId"]))
        except (UnicodeError, ValueError, KeyError, TypeError, AttributeError):
            return {"error": "Invalid local Codex request."}
        if operation not in ("start", "status", "cancel"):
            return {"error": "Invalid local Codex operation."}
        prompt = payload.get("prompt")
        if operation == "start" and (not isinstance(prompt, str) or not prompt.strip()):
            return {"error": "Codex prompt is required."}
        return self.server.dispatch(operation, execution_id, prompt)


def wait_for_codex(process, prompt, cancelled):
    deadline = time.monotonic() + RUN_TIMEOUT
    while not cancelled.is_set() and time.monotonic() < deadline:
        try:
            process.communicate(prompt, timeout=1)
            return None
        except subprocess.TimeoutExpired:
            prompt = None
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.communicate()
    return "Local Codex was cancelled." if cancelled.is_set() else "Local Codex timed out."


def run_codex(repository, prompt, cancelled):
    with tempfile.TemporaryDirectory(prefix="superplane-codex-") as temporary:
        output = Path(temporary) / "response.txt"
        command = [
            "codex", "--ask-for-approval", "never", "exec", "--ephemeral",
            "--sandbox", "workspace-write", "--output-last-message", str(output), "-",
        ]
        environment = os.environ.copy()
        environment.pop("OPENAI_API_KEY", None)
        environment.pop("CODEX_API_KEY", None)
        try:
            with subprocess.Popen(
                command, cwd=repository, env=environment, stdin=subprocess.PIPE, text=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            ) as process:
                error = wait_for_codex(process, prompt, cancelled)
                if error:
                    return {"error": error}
                if process.returncode:
                    return {"error": f"Local Codex exited with status {process.returncode}."}
            with output.open("rb") as result:
                message = result.read(MAX_OUTPUT + 1)
        except OSError:
            return {"error": "Local Codex could not start or did not write a result."}
        if len(message) > MAX_OUTPUT:
            return {"error": "Local Codex result exceeds the size limit."}
        return {"output": message.decode("utf-8", errors="replace")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    args = parser.parse_args()
    if not (args.repository / ".git").exists():
        parser.error("--repository must point to a Git checkout")
    if not args.socket.is_absolute():
        parser.error("--socket must be an absolute path")
    try:
        directory = args.socket.parent.stat()
    except OSError as error:
        parser.error(f"cannot open socket directory: {error}")
    if directory.st_uid != os.getuid() or stat.S_IMODE(directory.st_mode) != 0o700:
        parser.error("socket directory must be owned by this user and have mode 0700")

    os.umask(0o077)
    with CodexBridge(str(args.socket), args.repository.resolve()) as bridge:
        def stop(_signum, _frame):
            bridge.cancel_active_run()
            threading.Thread(target=bridge.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        try:
            bridge.serve_forever()
        finally:
            args.socket.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
