# Forge — Autonomous Software Engineer

Forge is an engineering assistant that turns a GitHub issue into a reviewable code change and can prepare a draft pull request for a specifically configured test repository. People stay in control of generated changes and merging.

## Problem statement

Turning a GitHub issue into a safe code change requires manually finding the relevant code, clarifying acceptance criteria, writing tests, validating a diff, and coordinating review. Forge is intended to connect those steps while keeping generated changes inspectable and human-approved.

## Feature status

- Look up a **public** GitHub repository by `owner/repository` or its GitHub URL.
- View repository details and browse open, closed, or all issues.
- Select an issue to review its description and run an explicit, model-backed requirements analysis.
- Edit the summary, requirements, acceptance criteria, implementation steps, assumptions, and risks; save the plan or mark it reviewed.
- Browse a filtered list of eligible source files (files over 16 KB are omitted); select existing context files and optionally specify new paths, then ask the configured model for a constrained, reviewable unified diff after the issue plan is marked reviewed. New proposals record their base commit and changed-file identities.
- Search file paths and contents by keyword in explicit batches of up to 10 eligible files; select results for a code proposal. This does not require the AI provider.
- Explicitly build a bounded local semantic index of a specific repository commit and search it by meaning using an on-device embedding model.
- Explicitly generate draft test code and a separate AI review from a reviewed plan and its saved diff; results are stored for that proposal and never run automatically.
- Investigate user-supplied test failure output using an AI debugging agent; it suggests hypotheses without running or reproducing tests.
- After browser authorization and explicit initiation, apply a saved diff to a downloaded GitHub snapshot in a disposable local Docker container and run the repository's existing pytest tests.
- Persist plans, draft diffs, and GitHub installation IDs in a local SQLite database. Installation access tokens are not stored in the database.
- Exclude pull requests from the issues list.
- Install a configured GitHub App and list repositories granted to that installation.
- Use the installation token for authorized repository and issue reads, including private repositories.
- With a reviewed proposal and explicit confirmation, create a branch and draft PR in one configured test repository; merging remains a human action.
- Validate API inputs and report GitHub API, missing-repository, and rate-limit errors.

This is still a local, single-user prototype. Draft PR creation is disabled by default; when enabled and explicitly confirmed, it writes a branch and draft PR to the one allowed GitHub repository. Forge never merges or writes to the host repository. A sandbox run applies the diff only inside its disposable container. Clicking **Analyze with AI** sends the selected issue's title, description, and labels to the configured provider. Clicking **Generate code proposal** sends the selected source files and reviewed plan; test generation or review sends the reviewed plan and saved diff. **Complete generated contents of changed files, including private code, are stored unencrypted in the local SQLite volume.** Debugging also sends the test output you paste; Forge does not save that output or the debugging response. Sandbox test output is not sent to the model automatically. GitHub credentials are never intentionally sent to the model. The source-file picker excludes common secret-file names and the backend rejects several common credential formats, but this is not a complete secret scanner; review selected files, plans, and test output before sending them. Test drafts, reviews, and debugging hypotheses are unverified AI output, not proof of test execution or safety.

## Architecture

```mermaid
flowchart LR
  User[User] --> UI[React + TypeScript]
  UI -->|same-origin /api| API[FastAPI]
  API -->|authorized reads; confirmed draft PR writes| GitHub[GitHub]
  API -->|issue text after user action| Model[OpenAI-compatible model]
  API --> Embedding[Local CPU embedding model]
  API --> DB[(SQLite workflow store)]
  Worker[Trusted host Docker worker] -->|local authenticated jobs| API
  Worker -->|creates isolated job| Sandbox[Disposable pytest container]
```

The browser only calls our API. Public repositories can be browsed without connecting an account. Optional private-repository access uses a GitHub App installation, short-lived installation tokens, and an HttpOnly session cookie. Installation IDs, issue plans, and draft diffs survive API restarts in a local SQLite volume; GitHub access tokens remain in process memory and are refreshed from GitHub after restart. Pending installation state remains in process memory. Use one API worker. Compose binds both services to localhost; this prototype is not ready for public deployment or multiple users.

## Demo screenshot

The source-file picker lists eligible files without sending their contents to the model:

![Forge source-file picker](docs/screenshots/phase-2-source-file-list.png)

## Design decisions

- Keep GitHub access server-side; the browser never receives an installation token. Writes are limited to explicitly confirmed draft PRs in the configured test repository.
- Make AI calls explicit. Issue analysis sends issue text only; code proposals send only selected source files and a reviewed plan.
- Require a reviewed plan before generating a proposal. Save the diff and complete generated changed-file contents locally for review; GitHub writes require separate explicit confirmation.
- Allow an explicitly authorized local worker to apply a saved diff only inside a resource-limited test container, without network, credentials, or the Docker socket. Containers are not a strong boundary for hostile code; use only trusted repositories on a trusted host.
- Test generation and diff review are separate opt-in model calls; they receive only the reviewed plan and saved diff, not full repository files. Their outputs are persisted against the latest proposal and invalidated when the plan or proposal changes.
- Limit source selection and reject common credential-bearing paths and recognizable token formats. This reduces exposure but is not a substitute for a full secret scanner or user review.
- Search eligible files on demand in bounded batches via GitHub. Results are ranked within each batch by matched path and content terms; source is not persisted as an index or sent to the model. Up to 200 verified public files are cached in API memory for five minutes to reduce repeated requests; private files are not retained in this keyword cache. This is keyword search, not semantic search.
- The separate opt-in semantic index uses local FastEmbed/ONNX inference and cosine similarity. It stores selected source excerpts and vectors in SQLite, including private source when explicitly requested. It is intentionally bounded, not pgvector or a complete repository index.
- Use local SQLite and Docker Compose for a simple single-user prototype. PostgreSQL, vector search, multi-user authentication, and cloud deployment remain planned production work.

## Stack

- React, TypeScript, Vite
- Python, FastAPI, Pydantic, HTTPX
- FastEmbed and ONNX Runtime for local CPU embeddings
- SQLite for local workflow persistence; PostgreSQL is a planned production migration
- Docker Compose for local development
- pytest and FastAPI's test client

## Run locally

To enable AI analysis and code proposals, set `LLM_API_KEY` and `LLM_MODEL` in `.env`. The provider must implement the OpenAI Chat Completions API and be available over HTTPS; `LLM_API_BASE_URL` defaults to `https://api.openai.com/v1`. Keep `.env` private and never put actual credentials in `.env.example`. The UI shows whether settings are loaded, but this does not verify the key or model with the provider. Restart Compose after changing `.env`. Without these settings, repository browsing and manual plan editing still work, while AI actions return a configuration error.

For a Google AI Studio key, set `LLM_API_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai` and choose a Gemini model available to your account. For an OpenAI key, use `https://api.openai.com/v1` and an available OpenAI model. Keys, model names, and URLs must belong to the same provider.

For keyword search, load repository files under **Code proposal**, enter search terms, and click **Search files**. Each batch reads up to 10 file contents and ranks matches within that batch; use **Next batch** to continue. Repeated searches reuse verified public source files held briefly in memory, but still fetch repository metadata and the tree from GitHub. Private source files are not retained in this keyword cache. GitHub API rate limits apply, especially for unauthenticated public requests; rate-limit errors include the reset or retry time when GitHub supplies one. The first 1,000 eligible files are searchable at most; GitHub may also return a truncated tree. Files with invalid text or recognized credentials are skipped and counted. Results may change as the default branch changes; keyword search creates no repository snapshot or persistent index.

### Local semantic search

Select an issue and click **Index repository locally** in **Code proposal**. The first run downloads the public `BAAI/bge-small-en-v1.5` model (approximately 67 MB); inference runs locally on the CPU. Repository content and search queries are not sent to the model provider. The model cache persists in the `forge_models` Docker volume. Indexing uses GitHub API calls and can hit rate limits, particularly without a connected GitHub App.

The index covers at most the first 25 eligible files in alphabetical order, up to 200 chunks of 600 characters, from one recorded default-branch commit. Files must be regular text-like source files no larger than 16 KB; common secret paths, symlinks, invalid text, and recognizable credentials are excluded. This is not a complete secret scanner. If the file, chunk, or GitHub tree limit is reached, the index is marked partial. Search returns up to five similarity-ranked excerpts; scores are suggestions, not correctness guarantees. Load the repository file list to select a result for a proposal. Proposals read the current branch, which may have changed since indexing; rebuild to refresh the index. Indexing is manual and is not automatically included in AI analysis or generation.

**Privacy:** indexing writes source excerpts and embeddings, including private repository content, unencrypted to the local SQLite workflow volume. Only index repositories whose content may be stored there. Searches are not saved. Delete an index in Forge; if GitHub access was revoked and the UI cannot access it, someone with local Docker access can remove its database records with:

```sh
docker compose exec -T api python -c 'import sys; from app.workflow_store import delete_semantic_index; delete_semantic_index(sys.argv[1])' OWNER/REPOSITORY
```

Deletion is logical, not guaranteed secure erasure of filesystem blocks, backups, or snapshots. The previous index remains available if a rebuild fails. Index job status is held in API memory and lost on restart; completed indexes persist.

### Docker Compose

Requires Docker with Compose:

```sh
python3 sandbox/worker.py setup
docker compose up --build
```

The first command creates private local sandbox credentials; execution stays disabled until you run and unlock the worker. Open [http://localhost:5173](http://localhost:5173). The API documentation is at [http://localhost:8001/docs](http://localhost:8001/docs) by default; change `API_PORT` in `.env` to use another host port.

### Optional: local Docker sandbox

The sandbox is restricted to repositories you trust: Docker containers, especially on a shared host, are weaker isolation than disposable virtual machines. The trusted worker has Docker daemon access and must run as your normal, non-root user. Never expose the API or worker to an untrusted network. A different local user must not be able to read your `.forge` directory.

From the project root, with Docker running:

```sh
python3 sandbox/worker.py setup
docker build -t forge-sandbox-runner:local sandbox
docker compose up -d --build
python3 sandbox/worker.py run
```

Keep the last command running in its terminal. If `API_PORT` is not `8001`, pass `--api-port YOUR_PORT` to the worker. In a separate terminal, run `python3 sandbox/worker.py authorize` and paste the resulting private code into the sandbox section of Forge. Unlocking is valid in that browser for up to 12 hours or until the API restarts. The worker credential and the separate browser authorization code are created with private permissions in the ignored `.forge/` directory; do not share or commit them. To revoke them, stop the worker and API, delete the two specific token files in `.forge/`, rerun setup, and restart both.

Select a reviewed plan and saved code proposal, then explicitly click **Run pytest in local sandbox**. New proposals use their recorded base commit; older proposals without a recorded base use the current default branch and are labeled as unverified. Forge checks that the diff applies and displays the actual commit and result. Results become stale if the plan or proposal changes. Private repositories require a connected GitHub App with Contents read access. Repository archives are limited to 12 MiB compressed, 64 MiB extracted, 8 MiB per file, and 4,000 entries; links and Git metadata are rejected. Only one run is active at a time.

The fixed command is `python -I -m pytest -q` using Python 3.12 and pytest preinstalled in the trusted image. Dependencies and external pytest plugins are not installed; repository test and `conftest.py` code still executes. Projects needing additional packages, services, network access, another language, or symbolic links may fail or be rejected. Generated test drafts are **not** applied or run. The job container runs as a non-root UID, with no network or Docker socket, a read-only root filesystem and input mount, temporary writable filesystems, dropped capabilities, and CPU, memory, process, time, and output limits. The worker temporarily writes the downloaded snapshot and diff into a private host temporary directory; the API keeps jobs and results in memory for up to one hour or until restart. Logs may contain repository data or secrets: review and sanitize them before sharing. A successful result means only that pytest exited successfully in this restricted environment; tests may be skipped.

For a non-Compose API, run setup and set `FORGE_SANDBOX_TOKEN_FILE` and `FORGE_SANDBOX_USER_TOKEN_FILE` to the absolute paths of the two files before starting the API. The worker connects only to `127.0.0.1`.

### Optional: draft pull requests

Draft PR creation is off by default. Choose a dedicated test repository and set `FORGE_PR_ALLOWED_REPOSITORY=owner/repo` in your private `.env`, then restart Compose. Install the GitHub App on that repository and grant it **Contents: read and write** and **Pull requests: read and write**; accept any requested installation permission update. Scope the installation to the test repository where possible. Write permission grants the App broader capabilities than Forge exposes.

Creating a branch or draft PR can trigger GitHub Actions or other repository automation. Disable Actions in the test repository until the workflow and changes have been reviewed. Generate and review a new proposal, unlock local actions using the same browser authorization code described above, then select **Prepare draft PR**, type the repository name, and confirm. The worker need not be running to create a PR, but its local authorization must be set up. Forge validates the saved diff, base commit, file identities and default branch before creation; existing proposals without stored generated contents must be regenerated. Changes to `.github/workflows/` are rejected. The result is a draft PR only: review the code and tests in GitHub and merge manually if appropriate.

For an issue that needs a new file, select at least one existing source file for context and enter each new relative path under **New file paths**, one per line. The total of existing and new paths is limited to five. Forge checks that new paths are safe and absent from the complete recorded base tree; new empty files are not supported. The model may only change selected existing files or the explicitly permitted new paths. A new test file included in the proposal diff is applied during sandbox testing; separately generated test drafts remain suggestions and are not applied.

PR attempts are recorded in the local database; up to 50 recent attempts for an issue are shown even after its plan changes. If a request fails or is interrupted during a GitHub write, the branch or PR may still exist: inspect the recorded branch and GitHub pull requests before any retry or new proposal. Forge does not automatically retry an attempt. A stale base or edited plan requires a new reviewed proposal.

### Run without Docker

In one terminal, from the project root:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cd backend
uvicorn app.main:app --reload
```

In another terminal:

```sh
cd frontend
npm ci
npm run dev
```

The frontend's Vite proxy forwards `/api` requests to the API service. Copy `.env.example` to `.env` to override the Compose defaults. When running Vite directly on your host, its default proxy is `http://localhost:8000`; set `API_PROXY_TARGET` to change it. Set `FRONTEND_ORIGIN` to change the API's allowed browser origin.

## Enable GitHub App access

The public-repository flow works without GitHub credentials. To enable installation, private-repository browsing, and source-file reads:

1. Create a GitHub App. Set its **Setup URL** to `http://localhost:5173/api/github/setup` for local development.
2. Grant **Repository permissions**: **Metadata: Read-only**, **Issues: Read-only**, and **Contents: Read-only**. Do not grant write permissions.
3. Generate an App private key, then copy `.env.example` to `.env` and set `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, and `GITHUB_APP_PRIVATE_KEY`. For the private key, preserve PEM newlines or encode each newline as `\n`.
4. Run `docker compose up --build` again and use **Connect GitHub** to install the App on an account or selected repositories.

Never commit `.env` or paste a private key or AI API key into chat. GitHub App setup callbacks use a one-time state value and an HttpOnly cookie with a 30-minute expiry. If GitHub opens its installation settings instead of returning to Forge, return to Forge in the same browser and paste the installation URL or ID shown in GitHub's address bar to finish connecting. The repository picker fetches all pages of repositories granted to the App installation. For HTTPS deployments, set `COOKIE_SECURE=true` and update both `FRONTEND_ORIGIN` and the App's Setup URL. Public deployment additionally requires real user authentication, authorization, a production database, and hardened secret management. Private source-file reads require **Contents: Read-only**; the optional draft PR feature requires the write permissions described above.

The SQLite database is stored in the `forge_workflows` Docker volume. Back it up before removing that volume. If you connected GitHub before this persistence change, reconnect once after rebuilding; new installation sessions survive API restarts.

## Tests and build

From the project root:

```sh
python -m pip install -r requirements.txt
(cd backend && python -m pytest)
```

With the sandbox image built, test extraction and run harmless real Docker smoke tests:

```sh
FORGE_DOCKER_SMOKE=1 python3 -m unittest -v sandbox.test_runner
```

With the Compose API image also built and GitHub reachable, an additional end-to-end smoke test uses an isolated database and a public repository:

```sh
FORGE_E2E_SMOKE=1 python3 -m unittest -v sandbox.test_end_to_end
```

After installing dependencies and the local model, test real public GitHub indexing and local retrieval:

```sh
cd backend && FORGE_SEMANTIC_LIVE=1 python -m pytest -q tests/test_semantic_live.py
```

`FORGE_GITHUB_LIVE=1 python -m pytest -q tests/test_proposal_live.py` (from `backend/`) checks proposal snapshot pinning against a public GitHub repository with a mocked model.

Build and lint the frontend:

```sh
cd frontend
npm run build
npm run lint
```

## API

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness check |
| `GET` | `/api/ai/status` | Check whether AI settings are present and well formed, without contacting the provider |
| `GET` | `/api/repositories/{owner}/{repo}` | Public repository details |
| `GET` | `/api/repositories/{owner}/{repo}/issues?state=open&page=1&per_page=20` | Paginated issues; `state` is `open`, `closed`, or `all` |
| `GET` | `/api/repositories/{owner}/{repo}/issues/{number}/analysis` | Read a saved issue plan, if present |
| `POST` | `/api/repositories/{owner}/{repo}/issues/{number}/analysis` | Analyze the issue with the configured model and save a draft |
| `PUT` | `/api/repositories/{owner}/{repo}/issues/{number}/analysis` | Save edited plan fields and review status |
| `GET` | `/api/repositories/{owner}/{repo}/source-files` | List a bounded set of text-like source files; common secret paths are excluded |
| `POST` | `/api/repositories/{owner}/{repo}/source-search` | Search a batch of eligible files by keywords; accepts `query` and optional zero-based `offset` |
| `GET` | `/api/repositories/{owner}/{repo}/semantic-index` | Read local index metadata after checking GitHub access |
| `POST` | `/api/repositories/{owner}/{repo}/semantic-index` | Explicitly start bounded local indexing |
| `GET` | `/api/repositories/{owner}/{repo}/semantic-index/jobs/{id}` | Read in-memory indexing progress |
| `DELETE` | `/api/repositories/{owner}/{repo}/semantic-index` | Delete the locally stored index after checking GitHub access |
| `POST` | `/api/repositories/{owner}/{repo}/semantic-search` | Search the stored local index using the local embedding model |
| `GET` | `/api/repositories/{owner}/{repo}/issues/{number}/proposals/latest` | Read the latest saved code diff |
| `POST` | `/api/repositories/{owner}/{repo}/issues/{number}/proposals` | Generate a draft diff from selected existing `file_paths` and optional explicit `new_file_paths` (five paths combined) and a reviewed plan |
| `GET` | `/api/repositories/{owner}/{repo}/issues/{number}/validations/latest` | Read saved test drafts and review findings for the current proposal |
| `POST` | `/api/repositories/{owner}/{repo}/issues/{number}/validations/tests` | Generate draft tests for the specified `proposal_id`; does not run them |
| `POST` | `/api/repositories/{owner}/{repo}/issues/{number}/validations/review` | Generate a diff-only AI review for the specified `proposal_id` |
| `POST` | `/api/repositories/{owner}/{repo}/issues/{number}/validations/debug` | Analyze user-provided `test_output` for the specified `proposal_id`; output and result are not persisted |
| `GET` | `/api/sandbox/status` | Check worker connectivity and whether this browser is unlocked |
| `POST` | `/api/sandbox/unlock` | Unlock sandbox runs and draft PR actions in this browser using the separate local authorization code |
| `POST` | `/api/repositories/{owner}/{repo}/issues/{number}/sandbox/runs` | Explicitly start an isolated pytest run for a saved `proposal_id` |
| `GET` | `/api/repositories/{owner}/{repo}/issues/{number}/sandbox/runs/{id}` | Read the in-memory run status, commit, output, and stale flag |
| `GET` | `/api/github/status` | GitHub App configuration and connection status |
| `GET` | `/api/github/draft-pr/status` | Report whether one draft PR test repository is configured |
| `GET` | `/api/repositories/{owner}/{repo}/issues/{number}/draft-pr` | Read the current proposal's recorded PR attempt |
| `GET` | `/api/repositories/{owner}/{repo}/issues/{number}/draft-pr/attempts` | Read up to 50 recent PR attempts for an issue, including previous proposals |
| `POST` | `/api/repositories/{owner}/{repo}/issues/{number}/draft-pr` | Explicitly create one draft PR after local authorization and repository/issue confirmation |
| `GET` | `/api/github/install` | Start the GitHub App installation flow |
| `GET` | `/api/github/setup` | Validate the installation callback and establish a session |
| `POST` | `/api/github/complete` | Finish an existing installation using its ID and the pending browser state |
| `GET` | `/api/github/repositories?page=1` | List a page of repositories granted to the connected installation (100 per page) |

Interactive OpenAPI documentation is available at `/docs`.

## Data model and design decisions

The local SQLite database currently has nine tables:

| Table | Key fields | Purpose |
| --- | --- | --- |
| `issue_workflows` | `repository_full_name`, `issue_number` (composite key) | The editable issue analysis, requirements, plan, assumptions, risks, review status, and timestamp |
| `code_proposals` | `proposal_id` | A saved draft unified diff, changed file paths, issue reference, and timestamp; regenerated when the plan changes |
| `code_proposal_bases` | `proposal_id` | The GitHub commit and changed-file blob identities recorded for newly generated proposals |
| `code_proposal_files` | `proposal_id`, `path` (composite key) | Complete generated changed-file contents, base blob and mode; an empty base blob identifies an explicitly new file; stored unencrypted |
| `pull_request_attempts` | `proposal_id` | Repository, issue, branch, status and PR URL; retained even if the plan changes |
| `installation_sessions` | SHA-256 hash of the session cookie | GitHub installation ID and session expiry; raw cookie IDs and GitHub access tokens are not stored |
| `validation_artifacts` | `proposal_id`, `kind` (composite key) | Generated test drafts and review findings tied to the latest code proposal |
| `semantic_indexes` | `repository_full_name` | Commit, embedding model, counts, truncation status, and timestamp for each local index |
| `semantic_chunks` | `repository_full_name`, `path`, `line` | Unencrypted indexed source excerpts and normalized embedding vectors |

Important boundaries: model responses are schema-validated; generated file paths must match selected existing files or explicitly permitted new paths verified absent at the recorded base; files over 16 KB, common secret paths, and several recognizable credential formats are rejected. Sandbox diffs are applied only in an explicitly started run. Optional GitHub writes are limited by Forge to a confirmed draft PR in one configured repository, though App permissions themselves are broader. Local data is shared within this single-user instance; do not expose it to a network or multiple users.

## Next milestones

1. **Done:** GitHub App read access, repository and issue browsing, model-backed issue analysis, saved/reviewed plans, and constrained draft code diffs.
2. Local bounded semantic indexing and search are implemented; add broader indexing and optional retrieved context for planning and code proposals.
3. Test generation, diff-only review drafts, and an opt-in Python/pytest Docker sandbox are implemented; add other runtimes and stronger VM isolation before running hostile code.
4. Debugging can analyze pasted failure output; add sandbox-generated test results and test-result-aware review for human approval.
5. Draft PR creation is opt-in and limited to one configured repository with explicit human confirmation. One draft PR was created in a dedicated test repository, where its six pytest tests passed; the user reported merging it. Broader repository support and validation remain future work.
6. Replace local SQLite with PostgreSQL/pgvector, add authentication and multi-user isolation, then consider Redis/LangGraph/AWS deployment. The GitHub Actions workflow currently provides CI; CD and live deployment need a chosen hosting target and credentials.

## GitHub Actions

`.github/workflows/ci.yml` runs the backend tests and frontend build/lint checks for pushes and pull requests. A deployment workflow is intentionally not enabled until a hosting target and deployment credentials are configured.

Repository code and issue content must be treated as untrusted input. Execution requires an isolated runner without ambient credentials; merging must always remain an explicit human action.
