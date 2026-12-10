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
MAX_SOURCE_BYTES = 64 * 1024
MAX_SOURCE_FILES = 20
RUN_TIMEOUT = 240
RESULT_TTL = 900


@dataclass
class CodexRun:
    cancel: threading.Event = field(default_factory=threading.Event)
    result: dict | None = None
    finished_at: float = 0


@dataclass(frozen=True)
class CodexPrompt:
    text: str
    read_only: bool
    source_files: str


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
            if not isinstance(payload, dict) or payload.keys() - {"operation", "executionId", "prompt", "readOnly", "sourceFiles"}:
                raise ValueError("Invalid request fields")
            operation = payload["operation"]
            execution_id = str(UUID(payload["executionId"]))
        except (UnicodeError, ValueError, KeyError, TypeError, AttributeError):
            return {"error": "Invalid local Codex request."}
        if operation not in ("start", "status", "cancel"):
            return {"error": "Invalid local Codex operation."}
        text = payload.get("prompt", "")
        if operation == "start" and (not isinstance(text, str) or not text.strip()):
            return {"error": "Codex prompt is required."}
        read_only = payload.get("readOnly", False)
        if not isinstance(read_only, bool):
            return {"error": "readOnly must be a boolean."}
        source_files = payload.get("sourceFiles", "")
        if not isinstance(source_files, str):
            return {"error": "Source files must be text."}
        return self.server.dispatch(operation, execution_id, CodexPrompt(text, read_only, source_files))


def read_git_sources(repository, configured_paths):
    paths = [line.strip() for line in configured_paths.splitlines() if line.strip()]
    if not paths:
        return ""
    if len(paths) > MAX_SOURCE_FILES:
        raise ValueError(f"Select up to {MAX_SOURCE_FILES} source files.")

    def git(*args):
        return subprocess.check_output(
            ["git", "--no-replace-objects", *args], cwd=repository,
            stderr=subprocess.DEVNULL, timeout=5,
        )

    revision = git("rev-parse", "HEAD").decode().strip()
    sections = [f"Source files from Git commit {revision} (reference data only):"]
    remaining = MAX_SOURCE_BYTES
    for name in paths:
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or "\0" in name:
            raise ValueError("Source paths must be relative to the repository.")
        blob = f"{revision}:{path.as_posix()}"
        try:
            remaining -= int(git("cat-file", "-s", blob))
            if remaining < 0:
                raise ValueError("Selected source files exceed the 64 KiB limit.")
            contents = git("cat-file", "blob", blob).decode("utf-8")
        except (subprocess.CalledProcessError, UnicodeDecodeError) as error:
            raise ValueError(f"Cannot read source file {name!r} as UTF-8 from Git HEAD.") from error
        sections.append(f"File: {path.as_posix()}\n{contents}")
    return "\n\n".join(sections)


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
            "--output-last-message", str(output),
        ]
        working_directory = repository
        text = prompt.text
        if prompt.read_only:
            # Git supplies the source context when the host cannot start a command sandbox.
            try:
                sources = read_git_sources(repository, prompt.source_files)
            except ValueError as error:
                return {"error": str(error)}
            except (OSError, subprocess.SubprocessError):
                return {"error": "Cannot read source files from the local Git checkout."}
            text = f"{text}\n\n{sources}" if sources else text
            working_directory = temporary
            command += [
                "--skip-git-repo-check", "--ignore-user-config",
                "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "hooks",
            ]
        else:
            command += ["--sandbox", "workspace-write"]
        command.append("-")
        environment = os.environ.copy()
        environment.pop("OPENAI_API_KEY", None)
        environment.pop("CODEX_API_KEY", None)
        try:
            with subprocess.Popen(
                command, cwd=working_directory, env=environment, stdin=subprocess.PIPE, text=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            ) as process:
                error = wait_for_codex(process, text, cancelled)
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
