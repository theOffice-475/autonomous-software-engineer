import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.routes import router
from app.github_app import router as github_app_router
from app.workflows import router as workflow_router
from app.code_generation import router as code_generation_router
from app.llm_client import router as llm_router
from app.validation_agents import router as validation_router
from app.sandbox_jobs import router as sandbox_router
from app.semantic_search import router as semantic_router
from app.pull_requests import router as pull_request_router

app = FastAPI(
    title="Autonomous Software Engineer",
    description="A safe, human-reviewed workflow for turning GitHub issues into pull requests.",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)

app.include_router(router)
app.include_router(github_app_router)
app.include_router(workflow_router)
app.include_router(code_generation_router)
app.include_router(llm_router)
app.include_router(validation_router)
app.include_router(sandbox_router)
app.include_router(semantic_router)
app.include_router(pull_request_router)


@app.get("/health", tags=["health"])
async def health_check() -> dict:
    return {"status": "ok"}
