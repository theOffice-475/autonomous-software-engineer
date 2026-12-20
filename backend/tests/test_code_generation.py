import base64
import asyncio
import json
from collections import OrderedDict

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import code_generation, workflow_store
from app.main import app

client = TestClient(app)


def repository_payload():
    return {
        "name": "app",
        "full_name": "acme/app",
        "description": "Test repository",
        "html_url": "https://github.com/acme/app",
        "private": False,
        "default_branch": "main",
    }


def install_github_stub(monkeypatch, file_content="def greet():\n    return 'old'\n", pinned=False, contents_sha="b" * 40):
    async def fake_token(request):
        return None

    async def fake_github_get(path, params=None, token=None):
        if path == "/repos/acme/app":
            return repository_payload()
        if path == "/repos/acme/app/git/trees/main":
            assert params == {"recursive": 1}
            return {
                "truncated": False,
                "tree": [
                    {"path": "src/app.py", "type": "blob", "mode": "100644", "sha": "b" * 40, "size": 40},
                    {"path": "src/link.py", "type": "blob", "mode": "120000", "sha": "d" * 40, "size": 10},
                    {"path": ".env", "type": "blob", "size": 50},
                    {"path": "secrets/config.py", "type": "blob", "size": 20},
                    {"path": "assets/logo.png", "type": "blob", "size": 25},
                ],
            }
        if path == "/repos/acme/app/commits/main":
            return {"sha": "a" * 40}
        if path == "/repos/acme/app/contents/src/app.py":
            assert params == {"ref": "a" * 40 if pinned else "main"}
            encoded = base64.b64encode(file_content.encode("utf-8")).decode("ascii")
            return {"encoding": "base64", "content": encoded, "sha": contents_sha}
        raise AssertionError(f"Unexpected GitHub request: {path}")

    monkeypatch.setattr(code_generation, "get_installation_access_token", fake_token)
    monkeypatch.setattr(code_generation, "github_get", fake_github_get)


def save_reviewed_plan():
    return workflow_store.save_workflow(
        repository_full_name="acme/app",
        issue_number=42,
        issue_title="Improve greeting",
        issue_url="https://github.com/acme/app/issues/42",
        content={
            "summary": "Improve greeting",
            "requirements": ["Return a friendlier greeting"],
            "acceptance_criteria": ["Greeting includes the new text"],
            "implementation_steps": ["Update greet"],
            "risks": [],
            "assumptions": [],
        },
        status="reviewed",
    )


def test_source_file_list_excludes_sensitive_and_binary_files(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    install_github_stub(monkeypatch)

    response = client.get("/api/repositories/acme/app/source-files")

    assert response.status_code == 200
    assert [item["path"] for item in response.json()["files"]] == ["src/app.py"]
    assert response.json()["truncated"] is False


def test_source_search_finds_content_and_paginates_without_sending_it_to_ai(monkeypatch):
    async def fake_tree(request, owner, repo):
        assert (owner, repo) == ("acme", "app")
        tree = [
            {"path": f"src/file{i:02}.py", "type": "blob", "mode": "100644", "size": 20}
            for i in range(12)
        ]
        tree.extend([
            {"path": ".env", "type": "blob", "size": 10},
            {"path": "image.png", "type": "blob", "size": 10},
        ])
        return code_generation.RepositorySummary.model_validate(repository_payload()), tree, None, False

    read_paths = []

    async def fake_read(owner, repo, branch, path, token):
        read_paths.append(path)
        if path == "src/file03.py":
            return "first line\nFix Greeting behavior\n"
        if path == "src/file11.py":
            return "GREETING on next page\n"
        return "unrelated content\n"

    async def fail_if_called(*args, **kwargs):
        raise AssertionError("Search must not call the AI provider")

    monkeypatch.setattr(code_generation, "_repository_and_tree", fake_tree)
    monkeypatch.setattr(code_generation, "_read_source_file", fake_read)
    monkeypatch.setattr(code_generation, "complete_json", fail_if_called)

    first = client.post(
        "/api/repositories/acme/app/source-search", json={"query": "greeting"}
    )
    assert first.status_code == 200
    assert first.json() == {
        "matches": [{"path": "src/file03.py", "line": 2, "excerpt": "Fix Greeting behavior"}],
        "searched": 10,
        "skipped": 0,
        "total": 12,
        "next_offset": 10,
        "truncated": False,
    }
    assert len(read_paths) == 10

    second = client.post(
        "/api/repositories/acme/app/source-search",
        json={"query": "greeting", "offset": 10},
    )
    assert second.status_code == 200
    assert second.json()["matches"][0]["path"] == "src/file11.py"
    assert second.json()["searched"] == 2
    assert second.json()["next_offset"] is None


def test_source_search_reports_skipped_files_and_tree_truncation(monkeypatch):
    async def fake_tree(request, owner, repo):
        tree = [
            {"path": "src/a.py", "type": "blob", "mode": "100644", "size": 20},
            {"path": "src/greeting.py", "type": "blob", "mode": "100644", "size": 20},
        ]
        return code_generation.RepositorySummary.model_validate(repository_payload()), tree, None, True

    async def fake_read(owner, repo, branch, path, token):
        if path == "src/a.py":
            raise HTTPException(status_code=422, detail="Invalid or sensitive file.")
        return "unrelated content\n"

    monkeypatch.setattr(code_generation, "_repository_and_tree", fake_tree)
    monkeypatch.setattr(code_generation, "_read_source_file", fake_read)
    response = client.post(
        "/api/repositories/acme/app/source-search", json={"query": "greeting"}
    )

    assert response.status_code == 200
    assert response.json() == {
        "matches": [{"path": "src/greeting.py", "line": None, "excerpt": None}],
        "searched": 1,
        "skipped": 1,
        "total": 2,
        "next_offset": None,
        "truncated": True,
    }


def test_source_search_skips_files_with_recognized_credentials(monkeypatch):
    install_github_stub(
        monkeypatch, file_content="API_KEY = 'sk-123456789012345678901234'"
    )
    response = client.post(
        "/api/repositories/acme/app/source-search", json={"query": "API_KEY"}
    )

    assert response.status_code == 200
    assert response.json()["matches"] == []
    assert response.json()["skipped"] == 1


def test_search_caches_only_verified_public_files_and_refreshes_changes(monkeypatch):
    sha = "a" * 40
    repository = repository_payload()
    reads = []
    monkeypatch.setattr(code_generation, "_public_source_cache", OrderedDict())

    async def fake_tree(request, owner, repo):
        tree = [{"path": "src/app.py", "type": "blob", "mode": "100644", "size": 20, "sha": sha}]
        return code_generation.RepositorySummary.model_validate(repository), tree, None, False

    async def fake_github_get(path, params=None, token=None):
        reads.append(path)
        return {
            "encoding": "base64",
            "content": base64.b64encode(b"hello world\n").decode("ascii"),
            "sha": sha,
        }

    monkeypatch.setattr(code_generation, "_repository_and_tree", fake_tree)
    monkeypatch.setattr(code_generation, "github_get", fake_github_get)
    url = "/api/repositories/acme/app/source-search"
    for query in ("hello", "world"):
        assert client.post(url, json={"query": query}).status_code == 200
    assert len(reads) == 1

    sha = "b" * 40
    assert client.post(url, json={"query": "hello"}).status_code == 200
    assert len(reads) == 2
    repository["private"] = True
    for _ in range(2):
        assert client.post(url, json={"query": "hello"}).status_code == 200
    assert len(reads) == 4


def test_search_does_not_cache_changed_or_secret_files(monkeypatch):
    sha = "a" * 40
    file_sha = "b" * 40
    content = b"hello world"
    reads = []
    monkeypatch.setattr(code_generation, "_public_source_cache", OrderedDict())

    async def fake_tree(request, owner, repo):
        tree = [{"path": "src/app.py", "type": "blob", "mode": "100644", "size": 20, "sha": sha}]
        return code_generation.RepositorySummary.model_validate(repository_payload()), tree, None, False

    async def fake_github_get(path, params=None, token=None):
        reads.append(path)
        return {
            "encoding": "base64",
            "content": base64.b64encode(content).decode("ascii"),
            "sha": file_sha,
        }

    monkeypatch.setattr(code_generation, "_repository_and_tree", fake_tree)
    monkeypatch.setattr(code_generation, "github_get", fake_github_get)
    url = "/api/repositories/acme/app/source-search"
    assert client.post(url, json={"query": "hello"}).status_code == 409
    assert not code_generation._public_source_cache
    file_sha = sha
    content = b"API_KEY = 'sk-123456789012345678901234'"
    for _ in range(2):
        response = client.post(url, json={"query": "API_KEY"})
        assert response.status_code == 200
        assert response.json()["skipped"] == 1
    assert len(reads) == 3
    assert not code_generation._public_source_cache


def test_public_source_cache_expires_and_is_bounded(monkeypatch):
    cache = OrderedDict()
    reads = []
    monkeypatch.setattr(code_generation, "_public_source_cache", cache)

    async def fake_read(owner, repo, branch, path, token, expected_sha=None):
        reads.append(path)
        return "example"

    monkeypatch.setattr(code_generation, "_read_source_file", fake_read)

    async def exercise_cache():
        for index in range(code_generation.PUBLIC_SOURCE_CACHE_SIZE + 1):
            await code_generation._read_public_source_for_search(
                "acme", "app", "main", f"src/{index}.py", None, "a" * 40
            )
        assert len(cache) == code_generation.PUBLIC_SOURCE_CACHE_SIZE
        assert ("acme/app", "src/0.py", "a" * 40) not in cache
        key = ("acme/app", "src/1.py", "a" * 40)
        cache[key] = (0, "expired")
        content = await code_generation._read_public_source_for_search(
            "acme", "app", "main", "src/1.py", None, "a" * 40
        )
        assert content == "example"

    asyncio.run(exercise_cache())
    assert reads.count("src/1.py") == 2


def test_source_search_surfaces_github_errors_and_rejects_empty_terms(monkeypatch):
    async def fake_tree(request, owner, repo):
        tree = [{"path": "src/a.py", "type": "blob", "mode": "100644", "size": 20}]
        return code_generation.RepositorySummary.model_validate(repository_payload()), tree, None, False

    async def fake_read(owner, repo, branch, path, token):
        raise HTTPException(status_code=429, detail="GitHub API rate limit reached.")

    monkeypatch.setattr(code_generation, "_repository_and_tree", fake_tree)
    monkeypatch.setattr(code_generation, "_read_source_file", fake_read)
    invalid = client.post(
        "/api/repositories/acme/app/source-search", json={"query": " ! "}
    )
    assert invalid.status_code == 422
    limited = client.post(
        "/api/repositories/acme/app/source-search", json={"query": "greeting"}
    )
    assert limited.status_code == 429
    assert "rate limit" in limited.json()["detail"]


def test_code_proposal_requires_a_reviewed_plan(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))

    response = client.post(
        "/api/repositories/acme/app/issues/42/proposals",
        json={"file_paths": ["src/app.py"]},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "Review and save the issue plan before generating a code proposal."
    )


def test_code_proposal_is_a_saved_diff_and_only_changes_selected_files(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_reviewed_plan()
    install_github_stub(monkeypatch, pinned=True)

    async def fake_complete_json(messages, max_tokens):
        assert max_tokens == 8_000
        context = json.loads(messages[1]["content"])
        assert context["approved_issue_plan"]["summary"] == "Improve greeting"
        assert context["selected_source_files"] == [
            {
                "path": "src/app.py",
                "content": "def greet():\n    return 'old'\n",
            }
        ]
        return {
            "files": [
                {
                    "path": "src/app.py",
                    "content": "def greet():\n    return 'hello'\n",
                }
            ]
        }

    monkeypatch.setattr(code_generation, "complete_json", fake_complete_json)

    response = client.post(
        "/api/repositories/acme/app/issues/42/proposals",
        json={"file_paths": ["src/app.py"]},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "draft"
    assert response.json()["file_paths"] == ["src/app.py"]
    assert response.json()["base_commit_sha"] == "a" * 40
    assert "-    return 'old'" in response.json()["diff"]
    assert "+    return 'hello'" in response.json()["diff"]
    proposal = workflow_store.get_latest_code_proposal("acme/app", 42)
    assert proposal is not None
    assert proposal["file_shas"] == {"src/app.py": "b" * 40}
    assert proposal["has_pr_content"] is True
    assert workflow_store.get_proposal_files(proposal["proposal_id"])[0]["content"] == "def greet():\n    return 'hello'\n"


def test_code_proposal_rejects_ai_changes_outside_selected_files(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_reviewed_plan()
    install_github_stub(monkeypatch, pinned=True)

    async def fake_complete_json(messages, max_tokens):
        return {
            "files": [
                {"path": "../outside.py", "content": "print('not allowed')"}
            ]
        }

    monkeypatch.setattr(code_generation, "complete_json", fake_complete_json)

    response = client.post(
        "/api/repositories/acme/app/issues/42/proposals",
        json={"file_paths": ["src/app.py"]},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == (
        "The AI provider proposed a file outside the selected source files."
    )
    assert workflow_store.get_latest_code_proposal("acme/app", 42) is None


def test_code_proposal_rejects_source_files_containing_credentials(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_reviewed_plan()
    install_github_stub(
        monkeypatch, file_content="API_KEY = 'sk-123456789012345678901234'", pinned=True
    )

    response = client.post(
        "/api/repositories/acme/app/issues/42/proposals",
        json={"file_paths": ["src/app.py"]},
    )

    assert response.status_code == 422
    assert "will not be sent to the AI provider" in response.json()["detail"]


def test_code_proposal_rejects_source_that_changed_at_the_base(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_reviewed_plan()
    install_github_stub(monkeypatch, pinned=True, contents_sha="c" * 40)
    response = client.post(
        "/api/repositories/acme/app/issues/42/proposals",
        json={"file_paths": ["src/app.py"]},
    )
    assert response.status_code == 409
    assert workflow_store.get_latest_code_proposal("acme/app", 42) is None


def test_diff_marks_missing_final_newlines_and_rejects_generated_credentials():
    revisions = code_generation.CodeGenerationContent(
        files=[code_generation.FileRevision(path="value.py", content="VALUE = 2")]
    )
    _, diff = code_generation._make_diff({"value.py": "VALUE = 1"}, revisions)
    assert diff == (
        "--- a/value.py\n+++ b/value.py\n@@ -1 +1 @@\n"
        "-VALUE = 1\n\\ No newline at end of file\n"
        "+VALUE = 2\n\\ No newline at end of file\n"
    )
    secret = code_generation.CodeGenerationContent(files=[
        code_generation.FileRevision(path="value.py", content="sk-123456789012345678901234")
    ])
    with pytest.raises(HTTPException) as exc:
        code_generation._make_diff({"value.py": "old"}, secret)
    assert exc.value.status_code == 502


def test_proposal_can_add_an_explicit_new_file(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_reviewed_plan()
    install_github_stub(monkeypatch, pinned=True)
    original_get = code_generation.github_get

    async def github_get(path, params=None, token=None):
        if path == f"/repos/acme/app/git/trees/{'a' * 40}":
            return {"truncated": False, "tree": [{"path": "src", "type": "tree"}, {"path": "src/app.py", "type": "blob"}]}
        return await original_get(path, params=params, token=token)

    async def model(messages, max_tokens):
        context = json.loads(messages[1]["content"])
        assert context["permitted_new_file_paths"] == ["test_app.py"]
        return {"files": [{"path": "test_app.py", "content": "def test_example():\n    assert True\n"}]}

    monkeypatch.setattr(code_generation, "github_get", github_get)
    monkeypatch.setattr(code_generation, "complete_json", model)
    response = client.post(
        "/api/repositories/acme/app/issues/42/proposals",
        json={"file_paths": ["src/app.py"], "new_file_paths": ["test_app.py"]},
    )
    assert response.status_code == 200, response.text
    proposal = workflow_store.get_latest_code_proposal("acme/app", 42)
    assert proposal["file_shas"] == {"test_app.py": ""}
    assert proposal["diff"].startswith("--- /dev/null\n+++ b/test_app.py\n")
    assert workflow_store.get_proposal_files(proposal["proposal_id"])[0]["mode"] == "100644"


@pytest.mark.parametrize("new_path", ["src/app.py", ".github/workflows/test.yml", "../escape.py", "src//new.py", ".git/config.py"])
def test_proposal_rejects_unsafe_or_conflicting_new_paths(monkeypatch, tmp_path, new_path):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_reviewed_plan()
    install_github_stub(monkeypatch, pinned=True)
    response = client.post(
        "/api/repositories/acme/app/issues/42/proposals",
        json={"file_paths": ["src/app.py"], "new_file_paths": [new_path]},
    )
    assert response.status_code == 422
    assert workflow_store.get_latest_code_proposal("acme/app", 42) is None


@pytest.mark.parametrize("tree", [
    {"truncated": False, "tree": [{"path": "test_app.py", "type": "blob"}]},
    {"truncated": False, "tree": [{"path": "tests", "type": "blob"}]},
    {"truncated": True, "tree": []},
])
def test_new_file_requires_complete_nonconflicting_base_tree(monkeypatch, tmp_path, tree):
    monkeypatch.setenv("WORKFLOW_DB_PATH", str(tmp_path / "workflow.sqlite3"))
    save_reviewed_plan()
    install_github_stub(monkeypatch, pinned=True)
    original_get = code_generation.github_get

    async def github_get(path, params=None, token=None):
        if path == f"/repos/acme/app/git/trees/{'a' * 40}":
            return tree
        return await original_get(path, params=params, token=token)

    monkeypatch.setattr(code_generation, "github_get", github_get)
    new_path = "tests/test_app.py" if tree.get("tree") and tree["tree"][0]["path"] == "tests" else "test_app.py"
    response = client.post(
        "/api/repositories/acme/app/issues/42/proposals",
        json={"file_paths": ["src/app.py"], "new_file_paths": [new_path]},
    )
    assert response.status_code in (409, 422)
    assert workflow_store.get_latest_code_proposal("acme/app", 42) is None
