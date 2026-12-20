"""Trusted local worker. Only disposable job containers execute repository code."""

import argparse
import base64
import json
import os
import selectors
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
TOKEN_DIR = PROJECT / ".forge"
TOKEN_FILE = TOKEN_DIR / "sandbox-token"
USER_TOKEN_FILE = TOKEN_DIR / "sandbox-user-token"
IMAGE = "forge-sandbox-runner:local"
MAX_OUTPUT = 60_000
TIME_LIMIT = 135


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise urllib.error.HTTPError(args[0].full_url, args[2], "Redirect refused", args[3], args[4])


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def setup() -> None:
    TOKEN_DIR.mkdir(mode=0o700, exist_ok=True)
    info = TOKEN_DIR.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise RuntimeError("The .forge directory must be owned by you and accessible only to you.")
    for path in (TOKEN_FILE, USER_TOKEN_FILE):
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            read_token(path)
            continue
        with os.fdopen(fd, "w", encoding="ascii") as output:
            output.write(secrets.token_urlsafe(32) + "\n")
    print("Local sandbox credentials are ready.")


def read_token(path: Path = TOKEN_FILE) -> str:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise RuntimeError("Sandbox credentials must be a private regular file owned by you.")
    token = path.read_text(encoding="ascii").strip()
    if len(token) < 32 or len(token) > 128:
        raise RuntimeError("Sandbox credentials are invalid.")
    return token


def request(port: int, token: str, path: str, body: dict) -> object:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Forge-Worker-Token": token},
        method="POST",
    )
    with OPENER.open(req, timeout=20) as response:
        return json.load(response)


def execute(job: dict) -> tuple[str, str]:
    name = f"forge-sandbox-{job['id']}"
    with tempfile.TemporaryDirectory(prefix="forge-sandbox-") as directory:
        root = Path(directory)
        (root / "snapshot.tar.gz").write_bytes(base64.b64decode(job["snapshot"], validate=True))
        (root / "proposal.diff").write_text(job["diff"], encoding="utf-8")
        command = [
            "docker", "run", "--rm", "--name", name,
            "--pull", "never", "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "128", "--memory", "512m", "--memory-swap", "512m",
            "--cpus", "1", "--log-driver", "none",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
            "--tmpfs", "/workspace:rw,noexec,nosuid,nodev,size=128m,mode=1777",
            "--mount", f"type=bind,src={root},dst=/input,readonly",
            IMAGE,
        ]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert process.stdout is not None
        output = bytearray()
        reason = None
        deadline = time.monotonic() + TIME_LIMIT
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                if time.monotonic() >= deadline:
                    reason = "timeout"
                    break
                for key, _ in selector.select(timeout=0.5):
                    data = os.read(key.fd, 8192)
                    if not data:
                        selector.unregister(key.fileobj)
                        break
                    remaining = MAX_OUTPUT - len(output)
                    output.extend(data[:remaining])
                    if len(data) > remaining:
                        reason = "output_limit"
                        break
                if reason:
                    break
        if reason:
            try:
                subprocess.run(["docker", "kill", name], capture_output=True, timeout=5, check=False)
            except subprocess.TimeoutExpired:
                pass
        try:
            code = process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            reason = reason or "timeout"
        process.stdout.close()
        text = output.decode("utf-8", errors="replace")
        if reason == "timeout" or code == 137:
            return "timeout", text + "\nRun exceeded its time or resource limit."
        if reason == "output_limit":
            return "error", text + "\nRun stopped because output exceeded the limit."
        status = {0: "passed", 10: "rejected", 11: "rejected", 12: "failed", 13: "no_tests"}.get(code, "error")
        return status, text


def run(port: int) -> None:
    if os.getuid() == 0:
        raise RuntimeError("Do not run the sandbox worker as root.")
    if shutil.which("docker") is None:
        raise RuntimeError("Docker CLI was not found.")
    token = read_token()
    image = subprocess.run(
        ["docker", "image", "inspect", IMAGE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
    )
    if image.returncode != 0:
        raise RuntimeError("Build the trusted sandbox image before starting the worker.")
    print(f"Sandbox worker listening for jobs from 127.0.0.1:{port}.", flush=True)
    while True:
        try:
            job = request(port, token, "/api/sandbox/worker/claim", {})
        except (OSError, ValueError):
            print("Cannot reach or authenticate with the local Forge API; retrying.", flush=True)
            time.sleep(5)
            continue
        if job is None:
            time.sleep(2)
            continue
        try:
            status, output = execute(job)
        except (OSError, ValueError, KeyError) as exc:
            status, output = "error", f"Worker failed to start the sandbox: {type(exc).__name__}."
        for attempt in range(5):
            try:
                request(port, token, f"/api/sandbox/worker/runs/{job['id']}/result", {"status": status, "output": output})
                break
            except (OSError, ValueError):
                if attempt == 4:
                    print("Could not report sandbox result to the API.", flush=True)
                else:
                    time.sleep(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Forge's trusted local Docker worker")
    parser.add_argument("action", choices=["setup", "authorize", "run"])
    parser.add_argument("--api-port", type=int, default=8001)
    args = parser.parse_args()
    try:
        if args.action == "setup":
            setup()
        elif args.action == "authorize":
            print(read_token(USER_TOKEN_FILE))
        else:
            run(args.api_port)
    except (OSError, RuntimeError) as exc:
        print(f"Sandbox worker: {exc}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nSandbox worker stopped.")
