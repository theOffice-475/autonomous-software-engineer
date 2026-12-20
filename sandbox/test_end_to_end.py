import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import uuid
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(os.getenv("FORGE_E2E_SMOKE") == "1", "Requires Docker images and GitHub access")
class SandboxEndToEnd(unittest.TestCase):
    def test_public_snapshot_through_api_worker_and_container(self):
        sys.path.insert(0, str(PROJECT / "backend"))
        from app import workflow_store

        with tempfile.TemporaryDirectory(prefix="forge-e2e-") as directory:
            root = Path(directory)
            data = root / "data"
            secrets_dir = root / "secrets"
            data.mkdir()
            secrets_dir.mkdir()
            worker_token = "worker-" + uuid.uuid4().hex
            user_token = "browser-" + uuid.uuid4().hex
            (secrets_dir / "sandbox-token").write_text(worker_token)
            (secrets_dir / "sandbox-user-token").write_text(user_token)
            def github_json(path):
                req = urllib.request.Request(
                    "https://api.github.com" + path,
                    headers={"User-Agent": "forge-sandbox-smoke", "Accept": "application/vnd.github+json"},
                )
                with urllib.request.urlopen(req, timeout=20) as response:
                    return json.load(response)

            base_sha = github_json("/repos/octocat/Hello-World/commits/master")["sha"]
            file_sha = github_json(f"/repos/octocat/Hello-World/contents/README?ref={base_sha}")["sha"]
            previous_db = os.environ.get("WORKFLOW_DB_PATH")
            os.environ["WORKFLOW_DB_PATH"] = str(data / "forge.sqlite3")
            try:
                plan = workflow_store.save_workflow(
                    repository_full_name="octocat/Hello-World",
                    issue_number=1,
                    issue_title="Synthetic test",
                    issue_url="https://github.com/octocat/Hello-World/issues/1",
                    content={
                        "summary": "Synthetic test",
                        "requirements": ["Test the sandbox"],
                        "acceptance_criteria": [],
                        "implementation_steps": ["Run the test"],
                        "risks": [],
                        "assumptions": [],
                    },
                    status="reviewed",
                )
                workflow_store.save_code_proposal(
                    proposal_id="e2e-proposal",
                    repository_full_name="octocat/Hello-World",
                    issue_number=1,
                    file_paths=["README"],
                    diff="--- a/README\n+++ b/README\n@@ -1 +1 @@\n-Hello World!\n+Hello Forge!\n",
                    expected_plan_updated_at=plan["updated_at"],
                    base_commit_sha=base_sha,
                    file_shas={"README": file_sha},
                )
            finally:
                if previous_db is None:
                    del os.environ["WORKFLOW_DB_PATH"]
                else:
                    os.environ["WORKFLOW_DB_PATH"] = previous_db

            name = "forge-e2e-" + uuid.uuid4().hex
            worker_process = None
            try:
                subprocess.run([
                    "docker", "run", "--rm", "-d", "--name", name,
                    "-p", "127.0.0.1::8000",
                    "--mount", f"type=bind,src={data},dst=/data",
                    "--mount", f"type=bind,src={secrets_dir},dst=/run/forge,readonly",
                    "-e", "WORKFLOW_DB_PATH=/data/forge.sqlite3",
                    "-e", "FORGE_SANDBOX_TOKEN_FILE=/run/forge/sandbox-token",
                    "-e", "FORGE_SANDBOX_USER_TOKEN_FILE=/run/forge/sandbox-user-token",
                    "project_two-api",
                ], check=True, stdout=subprocess.DEVNULL)
                address = subprocess.check_output(
                    ["docker", "port", name, "8000/tcp"], text=True
                ).strip()
                port = int(address.rsplit(":", 1)[1])
                origin = f"http://127.0.0.1:{port}"
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({}),
                    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
                )

                def request(path, body=None):
                    payload = None if body is None else json.dumps(body).encode()
                    req = urllib.request.Request(
                        origin + path, data=payload,
                        headers={"Content-Type": "application/json"},
                    )
                    with opener.open(req, timeout=30) as response:
                        return json.load(response)

                deadline = time.monotonic() + 20
                while True:
                    try:
                        request("/health")
                        break
                    except (OSError, socket.timeout):
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.2)
                env = {
                    "PATH": os.environ["PATH"],
                    "FORGE_TEST_TOKEN": str(secrets_dir / "sandbox-token"),
                    "FORGE_TEST_PORT": str(port),
                }
                worker_process = subprocess.Popen(
                    [
                        sys.executable, "-c",
                        "import os; from pathlib import Path; from sandbox import worker; "
                        "worker.read_token = lambda: Path(os.environ['FORGE_TEST_TOKEN']).read_text(); "
                        "worker.run(int(os.environ['FORGE_TEST_PORT']))",
                    ],
                    cwd=PROJECT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                )
                deadline = time.monotonic() + 20
                while not request("/api/sandbox/status")["worker_online"]:
                    if worker_process.poll() is not None:
                        self.fail("Test worker exited before connecting.")
                    if time.monotonic() > deadline:
                        self.fail("Test worker did not connect.")
                    time.sleep(0.2)
                request("/api/sandbox/unlock", {"code": user_token})
                base = "/api/repositories/octocat/Hello-World/issues/1/sandbox/runs"
                job_id = request(base, {"proposal_id": "e2e-proposal"})["id"]
                deadline = time.monotonic() + 150
                while True:
                    result = request(f"{base}/{job_id}")
                    if result["status"] not in ("queued", "running"):
                        break
                    if time.monotonic() > deadline:
                        self.fail("Sandbox run did not finish.")
                    time.sleep(0.5)
                self.assertEqual(result["status"], "no_tests", result)
                self.assertIn("No tests were collected", result["output"])
                self.assertEqual(len(result["commit_sha"]), 40)
                self.assertEqual(result["commit_sha"], base_sha)
                self.assertTrue(result["proposal_base_verified"])
            finally:
                if worker_process is not None:
                    worker_process.terminate()
                    worker_process.communicate(timeout=10)
                subprocess.run(
                    ["docker", "stop", "--time", "2", name],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                )


if __name__ == "__main__":
    unittest.main()
