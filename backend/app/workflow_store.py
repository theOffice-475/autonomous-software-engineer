import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Dict, Iterator, List, Optional


DEFAULT_DATABASE_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "forge.sqlite3")
)


def _session_key(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


@contextmanager
def _database() -> Iterator[sqlite3.Connection]:
    path = os.getenv("WORKFLOW_DB_PATH", DEFAULT_DATABASE_PATH)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS issue_workflows (
                repository_full_name TEXT NOT NULL COLLATE NOCASE,
                issue_number INTEGER NOT NULL,
                issue_title TEXT NOT NULL,
                issue_url TEXT NOT NULL,
                summary TEXT NOT NULL,
                requirements_json TEXT NOT NULL,
                acceptance_criteria_json TEXT NOT NULL,
                implementation_steps_json TEXT NOT NULL,
                risks_json TEXT NOT NULL,
                assumptions_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('draft', 'reviewed')),
                updated_at TEXT NOT NULL,
                PRIMARY KEY (repository_full_name, issue_number)
            );
            CREATE TABLE IF NOT EXISTS installation_sessions (
                session_id TEXT PRIMARY KEY,
                installation_id INTEGER NOT NULL,
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS code_proposals (
                proposal_id TEXT PRIMARY KEY,
                repository_full_name TEXT NOT NULL COLLATE NOCASE,
                issue_number INTEGER NOT NULL,
                file_paths_json TEXT NOT NULL,
                diff TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status = 'draft'),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS code_proposal_bases (
                proposal_id TEXT PRIMARY KEY,
                base_commit_sha TEXT NOT NULL,
                file_shas_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS code_proposal_files (
                proposal_id TEXT NOT NULL,
                path TEXT NOT NULL,
                base_sha TEXT NOT NULL,
                mode TEXT NOT NULL,
                content TEXT NOT NULL,
                PRIMARY KEY (proposal_id, path)
            );
            CREATE TABLE IF NOT EXISTS pull_request_attempts (
                proposal_id TEXT PRIMARY KEY,
                repository_full_name TEXT NOT NULL COLLATE NOCASE,
                issue_number INTEGER NOT NULL,
                base_commit_sha TEXT NOT NULL,
                branch TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT NOT NULL,
                pull_request_url TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS validation_artifacts (
                proposal_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('tests', 'review')),
                content_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (proposal_id, kind)
            );
            CREATE TABLE IF NOT EXISTS semantic_indexes (
                repository_full_name TEXT PRIMARY KEY COLLATE NOCASE,
                commit_sha TEXT NOT NULL,
                model_name TEXT NOT NULL,
                files_indexed INTEGER NOT NULL,
                files_skipped INTEGER NOT NULL,
                chunks_indexed INTEGER NOT NULL,
                truncated INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS semantic_chunks (
                repository_full_name TEXT NOT NULL COLLATE NOCASE,
                path TEXT NOT NULL,
                line INTEGER NOT NULL,
                content TEXT NOT NULL,
                embedding BLOB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS semantic_chunks_repository
                ON semantic_chunks(repository_full_name);
            """
        )
        connection.commit()
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _workflow_from_row(row: sqlite3.Row) -> Dict[str, object]:
    return {
        "repository_full_name": row["repository_full_name"],
        "issue_number": row["issue_number"],
        "issue_title": row["issue_title"],
        "issue_url": row["issue_url"],
        "summary": row["summary"],
        "requirements": json.loads(row["requirements_json"]),
        "acceptance_criteria": json.loads(row["acceptance_criteria_json"]),
        "implementation_steps": json.loads(row["implementation_steps_json"]),
        "risks": json.loads(row["risks_json"]),
        "assumptions": json.loads(row["assumptions_json"]),
        "status": row["status"],
        "updated_at": row["updated_at"],
    }


def get_workflow(
    repository_full_name: str, issue_number: int
) -> Optional[Dict[str, object]]:
    with _database() as connection:
        row = connection.execute(
            """
            SELECT * FROM issue_workflows
            WHERE repository_full_name = ? AND issue_number = ?
            """,
            (repository_full_name, issue_number),
        ).fetchone()
    return _workflow_from_row(row) if row is not None else None


def save_workflow(
    repository_full_name: str,
    issue_number: int,
    issue_title: str,
    issue_url: str,
    content: Dict[str, object],
    status: str,
) -> Dict[str, object]:
    updated_at = datetime.now(timezone.utc).isoformat()
    with _database() as connection:
        connection.execute(
            """
            DELETE FROM validation_artifacts
            WHERE proposal_id IN (
                SELECT proposal_id FROM code_proposals
                WHERE repository_full_name = ? AND issue_number = ?
            )
            """,
            (repository_full_name, issue_number),
        )
        connection.execute(
            """
            DELETE FROM code_proposal_files
            WHERE proposal_id IN (
                SELECT proposal_id FROM code_proposals
                WHERE repository_full_name = ? AND issue_number = ?
            )
            """,
            (repository_full_name, issue_number),
        )
        connection.execute(
            """
            DELETE FROM code_proposal_bases
            WHERE proposal_id IN (
                SELECT proposal_id FROM code_proposals
                WHERE repository_full_name = ? AND issue_number = ?
            )
            """,
            (repository_full_name, issue_number),
        )
        connection.execute(
            """
            DELETE FROM code_proposals
            WHERE repository_full_name = ? AND issue_number = ?
            """,
            (repository_full_name, issue_number),
        )
        connection.execute(
            """
            INSERT INTO issue_workflows (
                repository_full_name, issue_number, issue_title, issue_url,
                summary, requirements_json, acceptance_criteria_json,
                implementation_steps_json, risks_json, assumptions_json,
                status, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(repository_full_name, issue_number) DO UPDATE SET
                issue_title = excluded.issue_title,
                issue_url = excluded.issue_url,
                summary = excluded.summary,
                requirements_json = excluded.requirements_json,
                acceptance_criteria_json = excluded.acceptance_criteria_json,
                implementation_steps_json = excluded.implementation_steps_json,
                risks_json = excluded.risks_json,
                assumptions_json = excluded.assumptions_json,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (
                repository_full_name,
                issue_number,
                issue_title,
                issue_url,
                content["summary"],
                json.dumps(content["requirements"]),
                json.dumps(content["acceptance_criteria"]),
                json.dumps(content["implementation_steps"]),
                json.dumps(content["risks"]),
                json.dumps(content["assumptions"]),
                status,
                updated_at,
            ),
        )
        row = connection.execute(
            """
            SELECT * FROM issue_workflows
            WHERE repository_full_name = ? AND issue_number = ?
            """,
            (repository_full_name, issue_number),
        ).fetchone()
    if row is None:
        raise RuntimeError("The saved issue workflow could not be read.")
    return _workflow_from_row(row)


def save_installation_session(
    session_id: str, installation_id: int, expires_at: datetime
) -> None:
    with _database() as connection:
        connection.execute(
            """
            INSERT INTO installation_sessions (session_id, installation_id, expires_at)
            VALUES (?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                installation_id = excluded.installation_id,
                expires_at = excluded.expires_at
            """,
            (_session_key(session_id), installation_id, expires_at.isoformat()),
        )


def get_installation_id(session_id: str) -> Optional[int]:
    now = datetime.now(timezone.utc).isoformat()
    with _database() as connection:
        connection.execute(
            "DELETE FROM installation_sessions WHERE expires_at <= ?", (now,)
        )
        row = connection.execute(
            """
            SELECT installation_id FROM installation_sessions
            WHERE session_id = ? AND expires_at > ?
            """,
            (_session_key(session_id), now),
        ).fetchone()
    return int(row["installation_id"]) if row is not None else None


def save_code_proposal(
    proposal_id: str,
    repository_full_name: str,
    issue_number: int,
    file_paths: List[str],
    diff: str,
    expected_plan_updated_at: str,
    base_commit_sha: Optional[str] = None,
    file_shas: Optional[Dict[str, str]] = None,
    generated_files: Optional[List[Dict[str, str]]] = None,
) -> Optional[Dict[str, object]]:
    if (base_commit_sha is None) != (file_shas is None):
        raise ValueError("A proposal base and its file identities must be saved together.")
    if file_shas is not None and set(file_shas) != set(file_paths):
        raise ValueError("Proposal file identities do not match its changed files.")
    if generated_files is not None and (
        file_shas is None
        or len(generated_files) != len(file_paths)
        or {file["path"] for file in generated_files} != set(file_paths)
        or any(file["base_sha"] != file_shas[file["path"]] or file["mode"] not in ("100644", "100755") for file in generated_files)
    ):
        raise ValueError("Generated proposal files do not match their recorded base.")
    created_at = datetime.now(timezone.utc).isoformat()
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        plan = connection.execute(
            """
            SELECT status, updated_at FROM issue_workflows
            WHERE repository_full_name = ? AND issue_number = ?
            """,
            (repository_full_name, issue_number),
        ).fetchone()
        if plan is None or plan["status"] != "reviewed" or plan["updated_at"] != expected_plan_updated_at:
            return None
        connection.execute(
            """
            DELETE FROM validation_artifacts
            WHERE proposal_id IN (
                SELECT proposal_id FROM code_proposals
                WHERE repository_full_name = ? AND issue_number = ?
            )
            """,
            (repository_full_name, issue_number),
        )
        connection.execute(
            """
            INSERT INTO code_proposals (
                proposal_id, repository_full_name, issue_number,
                file_paths_json, diff, status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'draft', ?)
            """,
            (
                proposal_id,
                repository_full_name,
                issue_number,
                json.dumps(file_paths),
                diff,
                created_at,
            ),
        )
        if base_commit_sha is not None and file_shas is not None:
            connection.execute(
                """
                INSERT INTO code_proposal_bases (proposal_id, base_commit_sha, file_shas_json)
                VALUES (?, ?, ?)
                """,
                (proposal_id, base_commit_sha, json.dumps(file_shas)),
            )
        if generated_files is not None:
            connection.executemany(
                """
                INSERT INTO code_proposal_files (proposal_id, path, base_sha, mode, content)
                VALUES (?, ?, ?, ?, ?)
                """,
                [(proposal_id, file["path"], file["base_sha"], file["mode"], file["content"]) for file in generated_files],
            )
    return {
        "proposal_id": proposal_id,
        "repository_full_name": repository_full_name,
        "issue_number": issue_number,
        "file_paths": file_paths,
        "diff": diff,
        "status": "draft",
        "created_at": created_at,
        "base_commit_sha": base_commit_sha,
        "file_shas": file_shas,
        "has_pr_content": generated_files is not None,
    }


def save_validation_artifact(
    repository_full_name: str,
    issue_number: int,
    proposal_id: str,
    kind: str,
    content: Dict[str, object],
) -> Optional[Dict[str, object]]:
    created_at = datetime.now(timezone.utc).isoformat()
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        latest = connection.execute(
            """
            SELECT p.proposal_id FROM code_proposals p
            JOIN issue_workflows w ON w.repository_full_name = p.repository_full_name
                AND w.issue_number = p.issue_number
            WHERE p.repository_full_name = ? AND p.issue_number = ? AND w.status = 'reviewed'
            ORDER BY p.created_at DESC LIMIT 1
            """,
            (repository_full_name, issue_number),
        ).fetchone()
        if latest is None or latest["proposal_id"] != proposal_id:
            return None
        connection.execute(
            """
            INSERT INTO validation_artifacts (proposal_id, kind, content_json, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(proposal_id, kind) DO UPDATE SET
                content_json = excluded.content_json,
                created_at = excluded.created_at
            """,
            (proposal_id, kind, json.dumps(content), created_at),
        )
    return {"proposal_id": proposal_id, "content": content, "created_at": created_at}


def get_validation_artifacts(proposal_id: str) -> Dict[str, Dict[str, object]]:
    with _database() as connection:
        rows = connection.execute(
            """
            SELECT kind, content_json, created_at FROM validation_artifacts
            WHERE proposal_id = ?
            """,
            (proposal_id,),
        ).fetchall()
    return {
        row["kind"]: {
            "proposal_id": proposal_id,
            "content": json.loads(row["content_json"]),
            "created_at": row["created_at"],
        }
        for row in rows
    }


def get_latest_code_proposal(
    repository_full_name: str, issue_number: int
) -> Optional[Dict[str, object]]:
    with _database() as connection:
        row = connection.execute(
            """
            SELECT p.*, b.base_commit_sha, b.file_shas_json FROM code_proposals p
            LEFT JOIN code_proposal_bases b ON b.proposal_id = p.proposal_id
            WHERE p.repository_full_name = ? AND p.issue_number = ?
            ORDER BY p.created_at DESC
            LIMIT 1
            """,
            (repository_full_name, issue_number),
        ).fetchone()
        count = connection.execute(
            "SELECT COUNT(*) FROM code_proposal_files WHERE proposal_id = ?",
            (row["proposal_id"],),
        ).fetchone()[0] if row is not None else 0
    if row is None:
        return None
    return {
        "proposal_id": row["proposal_id"],
        "repository_full_name": row["repository_full_name"],
        "issue_number": row["issue_number"],
        "file_paths": json.loads(row["file_paths_json"]),
        "diff": row["diff"],
        "status": row["status"],
        "created_at": row["created_at"],
        "base_commit_sha": row["base_commit_sha"],
        "file_shas": json.loads(row["file_shas_json"]) if row["file_shas_json"] is not None else None,
        "has_pr_content": count == len(json.loads(row["file_paths_json"])) and count > 0,
    }


def get_proposal_files(proposal_id: str) -> List[Dict[str, str]]:
    with _database() as connection:
        rows = connection.execute(
            "SELECT path, base_sha, mode, content FROM code_proposal_files WHERE proposal_id = ? ORDER BY path",
            (proposal_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def begin_pull_request_attempt(
    repository_full_name: str,
    issue_number: int,
    proposal_id: str,
    expected_plan_updated_at: str,
    base_commit_sha: str,
    branch: str,
) -> bool:
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            """
            SELECT p.proposal_id, w.updated_at, w.status, b.base_commit_sha
            FROM code_proposals p
            JOIN issue_workflows w ON w.repository_full_name = p.repository_full_name
                AND w.issue_number = p.issue_number
            LEFT JOIN code_proposal_bases b ON b.proposal_id = p.proposal_id
            WHERE p.repository_full_name = ? AND p.issue_number = ?
            ORDER BY p.created_at DESC LIMIT 1
            """,
            (repository_full_name, issue_number),
        ).fetchone()
        if (
            current is None or current["proposal_id"] != proposal_id
            or current["updated_at"] != expected_plan_updated_at or current["status"] != "reviewed"
            or current["base_commit_sha"] != base_commit_sha
        ):
            return False
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO pull_request_attempts (
                proposal_id, repository_full_name, issue_number, base_commit_sha,
                branch, status, message, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'preparing', ?, ?)
            """,
            (
                proposal_id, repository_full_name, issue_number, base_commit_sha, branch,
                "Creating Git objects; no branch has been confirmed yet.",
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        return cursor.rowcount == 1


def update_pull_request_attempt(
    proposal_id: str, status: str, message: str, pull_request_url: Optional[str] = None
) -> None:
    with _database() as connection:
        cursor = connection.execute(
            """
            UPDATE pull_request_attempts
            SET status = ?, message = ?, pull_request_url = ?, updated_at = ?
            WHERE proposal_id = ? AND status IN ('preparing', 'branch_pending', 'branch_created', 'pr_pending')
            """,
            (status, message, pull_request_url, datetime.now(timezone.utc).isoformat(), proposal_id),
        )
    if cursor.rowcount != 1:
        raise RuntimeError("The pull request attempt could not be updated.")


def get_pull_request_attempt(proposal_id: str) -> Optional[Dict[str, object]]:
    with _database() as connection:
        row = connection.execute(
            """
            SELECT proposal_id, repository_full_name, issue_number, base_commit_sha,
                branch, status, message, pull_request_url, updated_at
            FROM pull_request_attempts WHERE proposal_id = ?
            """,
            (proposal_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def list_pull_request_attempts(repository_full_name: str, issue_number: int) -> List[Dict[str, object]]:
    with _database() as connection:
        rows = connection.execute(
            """
            SELECT proposal_id, repository_full_name, issue_number, base_commit_sha,
                branch, status, message, pull_request_url, updated_at
            FROM pull_request_attempts
            WHERE repository_full_name = ? AND issue_number = ?
            ORDER BY updated_at DESC
            LIMIT 50
            """,
            (repository_full_name, issue_number),
        ).fetchall()
    return [dict(row) for row in rows]


def save_semantic_index(
    repository_full_name: str,
    commit_sha: str,
    model_name: str,
    files_indexed: int,
    files_skipped: int,
    truncated: bool,
    chunks: List[Dict[str, object]],
) -> Dict[str, object]:
    created_at = datetime.now(timezone.utc).isoformat()
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "DELETE FROM semantic_chunks WHERE repository_full_name = ?",
            (repository_full_name,),
        )
        connection.executemany(
            """
            INSERT INTO semantic_chunks (repository_full_name, path, line, content, embedding)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (repository_full_name, chunk["path"], chunk["line"], chunk["content"], chunk["embedding"])
                for chunk in chunks
            ],
        )
        connection.execute(
            """
            INSERT INTO semantic_indexes (
                repository_full_name, commit_sha, model_name, files_indexed,
                files_skipped, chunks_indexed, truncated, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(repository_full_name) DO UPDATE SET
                commit_sha = excluded.commit_sha, model_name = excluded.model_name,
                files_indexed = excluded.files_indexed, files_skipped = excluded.files_skipped,
                chunks_indexed = excluded.chunks_indexed, truncated = excluded.truncated,
                created_at = excluded.created_at
            """,
            (
                repository_full_name, commit_sha, model_name, files_indexed,
                files_skipped, len(chunks), int(truncated), created_at,
            ),
        )
    return {
        "repository_full_name": repository_full_name,
        "commit_sha": commit_sha,
        "model_name": model_name,
        "files_indexed": files_indexed,
        "files_skipped": files_skipped,
        "chunks_indexed": len(chunks),
        "truncated": truncated,
        "created_at": created_at,
    }


def get_semantic_index(repository_full_name: str) -> Optional[Dict[str, object]]:
    with _database() as connection:
        row = connection.execute(
            "SELECT * FROM semantic_indexes WHERE repository_full_name = ?",
            (repository_full_name,),
        ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["truncated"] = bool(result["truncated"])
    return result


def get_semantic_chunks(repository_full_name: str) -> tuple[Optional[Dict[str, object]], List[Dict[str, object]]]:
    with _database() as connection:
        connection.execute("BEGIN")
        metadata = connection.execute(
            "SELECT * FROM semantic_indexes WHERE repository_full_name = ?",
            (repository_full_name,),
        ).fetchone()
        rows = connection.execute(
            "SELECT path, line, content, embedding FROM semantic_chunks WHERE repository_full_name = ?",
            (repository_full_name,),
        ).fetchall()
    if metadata is None:
        return None, []
    result = dict(metadata)
    result["truncated"] = bool(result["truncated"])
    return result, [dict(row) for row in rows]


def delete_semantic_index(repository_full_name: str) -> None:
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM semantic_chunks WHERE repository_full_name = ?", (repository_full_name,))
        connection.execute("DELETE FROM semantic_indexes WHERE repository_full_name = ?", (repository_full_name,))


