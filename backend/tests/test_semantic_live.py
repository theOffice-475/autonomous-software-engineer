import os
import time

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.mark.skipif(os.getenv("FORGE_SEMANTIC_LIVE") != "1", reason="Requires GitHub and the local embedding model")
def test_real_github_index_and_local_semantic_retrieval(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    base = "/api/repositories/octocat/Spoon-Knife"
    with TestClient(app) as client:
        started = client.post(f"{base}/semantic-index")
        assert started.status_code == 200, started.text
        job_id = started.json()["id"]
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            response = client.get(f"{base}/semantic-index/jobs/{job_id}")
            assert response.status_code == 200
            job = response.json()
            if job["status"] != "indexing":
                break
            time.sleep(0.5)
        else:
            pytest.fail("Real semantic indexing timed out.")
        assert job["status"] == "complete", job
        assert job["index"]["files_indexed"] == 3
        assert len(job["index"]["commit_sha"]) == 40
        found = client.post(f"{base}/semantic-search", json={"query": "HTML markup for the web page"})
        assert found.status_code == 200, found.text
        matches = found.json()["matches"]
        assert matches[0]["path"] == "index.html", matches
        assert matches[0]["line"] >= 1
        assert found.json()["index"]["commit_sha"] == job["index"]["commit_sha"]
