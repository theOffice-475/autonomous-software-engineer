import base64
import logging
import os
import re
import uuid
from typing import Optional
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, ValidationError, constr

from app.code_generation import (
    CodeGenerationContent,
    FileRevision,
    _is_safe_new_path,
    _make_diff,
    _new_path_conflicts,
    _read_source_file,
    _repository_access,
)
from app.github_app import get_installation_session
from app.github_client import github_get, github_post
from app.routes import GITHUB_SEGMENT_PATTERN, RepositorySummary
from app.sandbox_jobs import _access_allowed
from app.validation_agents import _current_proposal
from app.workflow_store import (
    begin_pull_request_attempt,
    get_proposal_files,
    get_pull_request_attempt,
    list_pull_request_attempts,
    update_pull_request_attempt,
)

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)
SHA_PATTERN = re.compile(r"[a-f0-9]{40}")
REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,39}/[A-Za-z0-9_.-]{1,100}")


class DraftPullRequestRequest(BaseModel):
    proposal_id: constr(min_length=1, max_length=100)
    confirm_repository: constr(min_length=3, max_length=140)
    confirm_issue_number: int


def _allowed_repository() -> Optional[str]:
    value = os.getenv("FORGE_PR_ALLOWED_REPOSITORY", "").strip()
    if not REPOSITORY_PATTERN.fullmatch(value):
        return None
    owner, repo = value.split("/")
    if owner in (".", "..") or repo in (".", ".."):
        return None
    return value


def _sha(value: object, detail: str) -> str:
    if not isinstance(value, str) or not SHA_PATTERN.fullmatch(value):
        raise HTTPException(status_code=502, detail=detail)
    return value


def _verify_current(owner: str, repo: str, issue_number: int, proposal_id: str, updated_at: str) -> None:
    plan, proposal = _current_proposal(owner, repo, issue_number)
    if proposal["proposal_id"] != proposal_id or plan["updated_at"] != updated_at:
        raise HTTPException(status_code=409, detail="The plan or proposal changed. Review it again.")


async def _branch_head(owner: str, repo: str, branch: str, token: str) -> str:
    result = await github_get(
        f"/repos/{owner}/{repo}/git/ref/heads/{quote(branch, safe='')}", token=token
    )
    obj = result.get("object") if isinstance(result, dict) else None
    return _sha(obj.get("sha") if isinstance(obj, dict) else None, "GitHub returned an invalid branch head.")


@router.get("/github/draft-pr/status")
async def draft_pr_status() -> dict:
    allowed = _allowed_repository()
    return {"enabled": allowed is not None, "allowed_repository": allowed}


@router.get("/repositories/{owner}/{repo}/issues/{issue_number}/draft-pr")
async def read_draft_pr(
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
    issue_number: int = Path(ge=1),
) -> Optional[dict]:
    await _repository_access(request, owner, repo)
    _, proposal = _current_proposal(owner, repo, issue_number)
    return get_pull_request_attempt(proposal["proposal_id"])


@router.get("/repositories/{owner}/{repo}/issues/{issue_number}/draft-pr/attempts")
async def read_draft_pr_attempts(
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
    issue_number: int = Path(ge=1),
) -> list[dict]:
    await _repository_access(request, owner, repo)
    return list_pull_request_attempts(f"{owner}/{repo}", issue_number)


@router.post("/repositories/{owner}/{repo}/issues/{issue_number}/draft-pr")
async def create_draft_pr(
    payload: DraftPullRequestRequest,
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
    issue_number: int = Path(ge=1),
) -> dict:
    name = f"{owner}/{repo}"
    allowed = _allowed_repository()
    if allowed is None:
        raise HTTPException(status_code=503, detail="Draft PRs are disabled. Configure one allowed test repository.")
    if allowed.lower() != name.lower():
        raise HTTPException(status_code=403, detail="This repository is not the configured PR test repository.")
    if not _access_allowed(request):
        raise HTTPException(status_code=403, detail="Unlock local actions in this browser before creating a PR.")
    if payload.confirm_repository.lower() != name.lower() or payload.confirm_issue_number != issue_number:
        raise HTTPException(status_code=422, detail="Confirm the exact repository and issue before creating a PR.")
    plan, proposal = _current_proposal(owner, repo, issue_number)
    if proposal["proposal_id"] != payload.proposal_id:
        raise HTTPException(status_code=409, detail="The proposal changed. Reload and review it.")
    if not proposal["has_pr_content"] or not proposal["base_commit_sha"]:
        raise HTTPException(status_code=409, detail="Regenerate this older proposal to prepare a draft PR.")
    if get_pull_request_attempt(payload.proposal_id) is not None:
        raise HTTPException(status_code=409, detail="A PR attempt already exists for this proposal. Inspect it before retrying.")
    base_sha = _sha(proposal["base_commit_sha"], "The proposal base commit is invalid.")
    session = await get_installation_session(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Connect the GitHub App before creating a draft PR.")
    token = session.access_token
    permissions = session.permissions
    if not isinstance(permissions, dict) or permissions.get("contents") != "write" or permissions.get("pull_requests") != "write":
        raise HTTPException(status_code=403, detail="The GitHub App needs Contents and Pull requests write permissions for the test repository.")
    repository_data = await github_get(f"/repos/{owner}/{repo}", token=token)
    try:
        repository = RepositorySummary.model_validate(repository_data)
    except ValidationError as exc:
        raise HTTPException(status_code=502, detail="GitHub returned an invalid repository.") from exc
    if repository.full_name.lower() != name.lower():
        raise HTTPException(status_code=409, detail="The repository identity changed. Reconfigure the allowed repository.")
    branch = repository.default_branch
    if await _branch_head(owner, repo, branch, token) != base_sha:
        raise HTTPException(status_code=409, detail="The default branch changed since this proposal. Regenerate and review it.")
    commit = await github_get(f"/repos/{owner}/{repo}/git/commits/{base_sha}", token=token)
    tree_data = commit.get("tree") if isinstance(commit, dict) else None
    tree_sha = _sha(tree_data.get("sha") if isinstance(tree_data, dict) else None, "GitHub returned an invalid base tree.")
    tree = await github_get(
        f"/repos/{owner}/{repo}/git/trees/{tree_sha}", params={"recursive": 1}, token=token
    )
    entries = tree.get("tree") if isinstance(tree, dict) else None
    if not isinstance(entries, list) or tree.get("truncated") or any(not isinstance(item, dict) for item in entries):
        raise HTTPException(status_code=422, detail="The base tree is incomplete; a safe draft PR cannot be prepared.")
    files = get_proposal_files(payload.proposal_id)
    paths = proposal["file_paths"]
    stored = {file["path"]: file for file in files}
    if len(files) != len(paths) or set(stored) != set(paths) or proposal["file_shas"] is None:
        raise HTTPException(status_code=409, detail="The saved proposal files are incomplete. Regenerate the proposal.")
    tree_files = {}
    for item in entries:
        path = item.get("path")
        if path in stored:
            if path in tree_files:
                raise HTTPException(status_code=502, detail="GitHub returned duplicate file entries.")
            tree_files[path] = item
    originals = {}
    revisions = []
    for path in paths:
        file = stored[path]
        item = tree_files.get(path)
        if not _is_safe_new_path(path) or proposal["file_shas"].get(path) != file["base_sha"]:
            raise HTTPException(status_code=409, detail="A proposal file does not match its recorded base.")
        if file["base_sha"] == "":
            if file["mode"] != "100644" or _new_path_conflicts(path, entries):
                raise HTTPException(status_code=409, detail="A new file path conflicts with the recorded base.")
            originals[path] = None
        else:
            if (
                item is None or item.get("type") != "blob"
                or item.get("mode") != file["mode"] or item.get("sha") != file["base_sha"]
            ):
                raise HTTPException(status_code=409, detail="A proposal file does not match its recorded base.")
            originals[path] = await _read_source_file(owner, repo, base_sha, path, token, expected_sha=file["base_sha"])
        try:
            revisions.append(FileRevision(path=path, content=file["content"]))
        except ValidationError as exc:
            raise HTTPException(status_code=409, detail="A saved proposal file is invalid. Regenerate the proposal.") from exc
    changed_paths, regenerated_diff = _make_diff(originals, CodeGenerationContent(files=revisions))
    if changed_paths != paths or regenerated_diff != proposal["diff"]:
        raise HTTPException(status_code=409, detail="Saved proposal files do not match the reviewed diff. Regenerate it.")
    _verify_current(owner, repo, issue_number, payload.proposal_id, plan["updated_at"])
    if await _branch_head(owner, repo, branch, token) != base_sha:
        raise HTTPException(status_code=409, detail="The default branch changed since this proposal. Regenerate and review it.")
    branch_name = f"forge/issue-{issue_number}-{uuid.uuid4().hex[:12]}"
    if not begin_pull_request_attempt(name, issue_number, payload.proposal_id, plan["updated_at"], base_sha, branch_name):
        raise HTTPException(status_code=409, detail="The plan changed or a PR attempt already exists. Reload and review it.")

    phase = "preparing"
    try:
        new_tree = []
        for path in paths:
            file = stored[path]
            blob = await github_post(
                f"/repos/{owner}/{repo}/git/blobs",
                json_body={"content": base64.b64encode(file["content"].encode("utf-8")).decode("ascii"), "encoding": "base64"},
                token=token,
            )
            blob_sha = _sha(blob.get("sha") if isinstance(blob, dict) else None, "GitHub returned an invalid blob.")
            new_tree.append({"path": path, "mode": file["mode"], "type": "blob", "sha": blob_sha})
        tree_result = await github_post(
            f"/repos/{owner}/{repo}/git/trees",
            json_body={"base_tree": tree_sha, "tree": new_tree},
            token=token,
        )
        new_tree_sha = _sha(tree_result.get("sha") if isinstance(tree_result, dict) else None, "GitHub returned an invalid tree.")
        commit_result = await github_post(
            f"/repos/{owner}/{repo}/git/commits",
            json_body={"message": f"Address issue #{issue_number}", "tree": new_tree_sha, "parents": [base_sha]},
            token=token,
        )
        new_commit_sha = _sha(commit_result.get("sha") if isinstance(commit_result, dict) else None, "GitHub returned an invalid commit.")
        _verify_current(owner, repo, issue_number, payload.proposal_id, plan["updated_at"])
        if await _branch_head(owner, repo, branch, token) != base_sha:
            raise HTTPException(status_code=409, detail="The default branch changed during PR preparation.")
        phase = "branch_pending"
        update_pull_request_attempt(payload.proposal_id, phase, "Branch creation is in progress; inspect GitHub if interrupted.")
        ref_result = await github_post(
            f"/repos/{owner}/{repo}/git/refs",
            json_body={"ref": f"refs/heads/{branch_name}", "sha": new_commit_sha},
            token=token,
        )
        ref_object = ref_result.get("object") if isinstance(ref_result, dict) else None
        if (
            not isinstance(ref_result, dict)
            or ref_result.get("ref") != f"refs/heads/{branch_name}"
            or not isinstance(ref_object, dict)
            or ref_object.get("sha") != new_commit_sha
        ):
            raise HTTPException(status_code=502, detail="GitHub returned an invalid branch response.")
        phase = "branch_created"
        update_pull_request_attempt(payload.proposal_id, phase, "The draft branch was created; the PR is not confirmed.")
        _verify_current(owner, repo, issue_number, payload.proposal_id, plan["updated_at"])
        title = re.sub(r"[\x00-\x1f\x7f]", " ", str(plan["issue_title"])).strip()
        title = f"Fix #{issue_number}: {title[:180]}" if title else f"Resolve issue #{issue_number}"
        phase = "pr_pending"
        update_pull_request_attempt(payload.proposal_id, phase, "PR creation is in progress; inspect GitHub if interrupted.")
        result = await github_post(
            f"/repos/{owner}/{repo}/pulls",
            json_body={
                "title": title, "head": branch_name, "base": branch, "draft": True,
                "body": f"Fixes #{issue_number}\n\nGenerated by Forge. Review the diff and run appropriate tests before merging.",
            },
            token=token,
        )
        number = result.get("number") if isinstance(result, dict) else None
        url = result.get("html_url") if isinstance(result, dict) else None
        head = result.get("head") if isinstance(result, dict) else None
        base = result.get("base") if isinstance(result, dict) else None
        parsed = urlsplit(url) if isinstance(url, str) else None
        if (
            not isinstance(number, int) or isinstance(number, bool) or number < 1
            or result.get("draft") is not True or result.get("state") != "open"
            or not isinstance(head, dict) or head.get("ref") != branch_name
            or not isinstance(base, dict) or base.get("ref") != branch
            or parsed is None or parsed.scheme != "https" or parsed.hostname != "github.com"
            or parsed.port not in (None, 443) or parsed.username is not None or parsed.password is not None
            or parsed.path.lower() != f"/{owner}/{repo}/pull/{number}".lower()
            or parsed.query or parsed.fragment
        ):
            raise HTTPException(status_code=502, detail="GitHub returned an invalid pull request response.")
        update_pull_request_attempt(payload.proposal_id, "created", "Draft pull request created. A human must review and merge it.", url)
    except Exception as exc:
        uncertain = phase in ("branch_pending", "branch_created", "pr_pending")
        message = (
            "The PR operation did not complete. Inspect the recorded branch and GitHub pull requests before retrying."
            if uncertain else "PR preparation failed before a branch was confirmed. Inspect GitHub before retrying."
        )
        if isinstance(exc, HTTPException):
            message += f" {exc.detail}"
        else:
            logger.error("Draft PR operation failed: %s", type(exc).__name__)
        update_pull_request_attempt(payload.proposal_id, "uncertain" if uncertain else "failed", message)
        raise HTTPException(status_code=exc.status_code if isinstance(exc, HTTPException) else 502, detail=message) from exc
    attempt = get_pull_request_attempt(payload.proposal_id)
    if attempt is None:
        raise HTTPException(status_code=500, detail="The PR result could not be read. Inspect GitHub before retrying.")
    return attempt
