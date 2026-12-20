from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, Field, ValidationError

from app.analysis_agent import AnalysisContent, analyze_issue
from app.github_app import get_installation_access_token
from app.github_client import github_get
from app.routes import GITHUB_SEGMENT_PATTERN, IssueSummary
from app.workflow_store import get_workflow, save_workflow

router = APIRouter(prefix="/api")


class WorkflowEditRequest(AnalysisContent):
    status: Literal["draft", "reviewed"] = "draft"


class WorkflowResponse(WorkflowEditRequest):
    repository_full_name: str
    issue_number: int
    issue_title: str
    issue_url: str
    updated_at: str


async def _get_issue(
    request: Request,
    owner: str,
    repo: str,
    issue_number: int,
) -> IssueSummary:
    token = await get_installation_access_token(request)
    result = await github_get(
        f"/repos/{owner}/{repo}/issues/{issue_number}",
        token=token,
    )
    if not isinstance(result, dict) or "pull_request" in result:
        raise HTTPException(
            status_code=404, detail="GitHub resource is not an issue."
        )
    try:
        return IssueSummary.model_validate(result)
    except ValidationError as exc:
        raise HTTPException(
            status_code=502, detail="GitHub returned an unexpected response."
        ) from exc


def _response_from_record(record: dict) -> WorkflowResponse:
    try:
        return WorkflowResponse.model_validate(record)
    except ValidationError as exc:
        raise HTTPException(
            status_code=500, detail="The saved issue plan has an invalid format."
        ) from exc


@router.get(
    "/repositories/{owner}/{repo}/issues/{issue_number}/analysis",
    response_model=Optional[WorkflowResponse],
)
async def get_issue_analysis(
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
    issue_number: int = Path(ge=1),
) -> Optional[WorkflowResponse]:
    repository_full_name = f"{owner}/{repo}"
    record = get_workflow(repository_full_name, issue_number)
    if record is None:
        return None

    await _get_issue(request, owner, repo, issue_number)
    return _response_from_record(record)


@router.post(
    "/repositories/{owner}/{repo}/issues/{issue_number}/analysis",
    response_model=WorkflowResponse,
)
async def create_issue_analysis(
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
    issue_number: int = Path(ge=1),
) -> WorkflowResponse:
    issue = await _get_issue(request, owner, repo, issue_number)
    analysis = await analyze_issue(
        repository_full_name=f"{owner}/{repo}",
        issue_number=issue_number,
        title=issue.title,
        body=issue.body or "",
        labels=[label.name for label in issue.labels],
    )
    record = save_workflow(
        repository_full_name=f"{owner}/{repo}",
        issue_number=issue_number,
        issue_title=issue.title,
        issue_url=issue.html_url,
        content=analysis.model_dump(),
        status="draft",
    )
    return _response_from_record(record)


@router.put(
    "/repositories/{owner}/{repo}/issues/{issue_number}/analysis",
    response_model=WorkflowResponse,
)
async def save_issue_analysis(
    payload: WorkflowEditRequest,
    request: Request,
    owner: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=39),
    repo: str = Path(pattern=GITHUB_SEGMENT_PATTERN, max_length=100),
    issue_number: int = Path(ge=1),
) -> WorkflowResponse:
    issue = await _get_issue(request, owner, repo, issue_number)
    record = save_workflow(
        repository_full_name=f"{owner}/{repo}",
        issue_number=issue_number,
        issue_title=issue.title,
        issue_url=issue.html_url,
        content=payload.model_dump(exclude={"status"}),
        status=payload.status,
    )
    return _response_from_record(record)
