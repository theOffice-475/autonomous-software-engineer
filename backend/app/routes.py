from datetime import datetime
from typing import List, Literal, Optional

from fastapi import APIRouter, HTTPException, Path, Query, Request
from pydantic import BaseModel, ValidationError

from app.github_client import github_get
from app.github_app import get_installation_access_token

router = APIRouter(prefix="/api")
GITHUB_SEGMENT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"
GITHUB_PAGE_SIZE = 100


class RepositorySummary(BaseModel):
    name: str
    full_name: str
    description: Optional[str] = None
    html_url: str
    private: bool
    default_branch: str


class GitHubUser(BaseModel):
    login: str


class IssueLabel(BaseModel):
    name: str
    color: str


class IssueSummary(BaseModel):
    number: int
    title: str
    body: Optional[str] = None
    state: str
    html_url: str
    created_at: datetime
    user: GitHubUser
    labels: List[IssueLabel]


@router.get("/repositories/{owner}/{repo}", response_model=RepositorySummary)
async def get_repository(
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
) -> RepositorySummary:
    path = f"/repos/{owner}/{repo}"
    token = await get_installation_access_token(request)
    if token:
        result = await github_get(path, token=token)
    else:
        result = await github_get(path)
    if not isinstance(result, dict):
        raise HTTPException(
            status_code=502, detail="GitHub returned an unexpected response."
        )
    try:
        return RepositorySummary.model_validate(result)
    except ValidationError as exc:
        raise HTTPException(
            status_code=502, detail="GitHub returned an unexpected response."
        ) from exc


@router.get(
    "/repositories/{owner}/{repo}/issues",
    response_model=List[IssueSummary],
)
async def get_repository_issues(
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
    state: Literal["open", "closed", "all"] = Query(default="open"),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
) -> List[IssueSummary]:
    path = f"/repos/{owner}/{repo}/issues"
    params = {"state": state, "page": page, "per_page": GITHUB_PAGE_SIZE}
    token = await get_installation_access_token(request)
    if token:
        result = await github_get(path, params=params, token=token)
    else:
        result = await github_get(path, params=params)
    if not isinstance(result, list):
        raise HTTPException(
            status_code=502, detail="GitHub returned an unexpected response."
        )
    if any(not isinstance(item, dict) for item in result):
        raise HTTPException(
            status_code=502, detail="GitHub returned an unexpected response."
        )
    try:
        return [
            IssueSummary.model_validate(item)
            for item in result
            if "pull_request" not in item
        ][:per_page]
    except ValidationError as exc:
        raise HTTPException(
            status_code=502, detail="GitHub returned an unexpected response."
        ) from exc
