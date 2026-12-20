export type IssueState = 'open' | 'closed' | 'all'

export interface Repository {
  name: string
  full_name: string
  description: string | null
  html_url: string
  private: boolean
  default_branch: string
}

export interface Issue {
  number: number
  title: string
  body: string | null
  state: 'open' | 'closed'
  html_url: string
  created_at: string
  user: { login: string }
  labels: { name: string; color: string }[]
}

export interface IssueAnalysis {
  repository_full_name: string
  issue_number: number
  issue_title: string
  issue_url: string
  summary: string
  requirements: string[]
  acceptance_criteria: string[]
  implementation_steps: string[]
  risks: string[]
  assumptions: string[]
  status: 'draft' | 'reviewed'
  updated_at: string
}

export type IssueAnalysisUpdate = Omit<
  IssueAnalysis,
  'repository_full_name' | 'issue_number' | 'issue_title' | 'issue_url' | 'updated_at'
>

export interface RepositorySourceFile {
  path: string
  size: number
}

export interface RepositorySourceFiles {
  files: RepositorySourceFile[]
  truncated: boolean
}

export interface SourceSearchResult {
  matches: { path: string; line: number | null; excerpt: string | null }[]
  searched: number
  skipped: number
  total: number
  next_offset: number | null
  truncated: boolean
}

export interface SemanticIndex {
  repository_full_name: string
  commit_sha: string
  model_name: string
  files_indexed: number
  files_skipped: number
  chunks_indexed: number
  truncated: boolean
  created_at: string
}

export interface SemanticSearchResult {
  index: SemanticIndex
  matches: { path: string; line: number; excerpt: string; score: number }[]
}

export interface SemanticIndexJob {
  id: string
  status: 'indexing' | 'complete' | 'error'
  message: string
  index: SemanticIndex | null
}

export interface CodeProposal {
  proposal_id: string
  repository_full_name: string
  issue_number: number
  file_paths: string[]
  diff: string
  status: 'draft'
  created_at: string
  base_commit_sha: string | null
  has_pr_content: boolean
}

export interface TestDraft {
  summary: string
  test_cases: { name: string; purpose: string; suggested_path: string | null; code: string }[]
  limitations: string[]
}

export interface CodeReview {
  summary: string
  findings: {
    severity: 'high' | 'medium' | 'low'
    title: string
    evidence: string
    recommendation: string
  }[]
  limitations: string[]
}

export interface DebugResult {
  proposal_id: string
  content: {
    summary: string
    hypotheses: { title: string; evidence: string; next_step: string }[]
    limitations: string[]
  }
}

export interface ValidationArtifact<T> {
  proposal_id: string
  content: T
  created_at: string
}

export interface ValidationArtifacts {
  proposal_id: string
  tests: ValidationArtifact<TestDraft> | null
  review: ValidationArtifact<CodeReview> | null
}

export interface GitHubStatus {
  configured: boolean
  connected: boolean
  pending_install: boolean
}

export interface AiStatus {
  configured: boolean
  message: string
}

export interface DraftPrSettings {
  enabled: boolean
  allowed_repository: string | null
}

export interface DraftPrAttempt {
  proposal_id: string
  repository_full_name: string
  issue_number: number
  base_commit_sha: string
  branch: string
  status: 'preparing' | 'branch_pending' | 'branch_created' | 'pr_pending' | 'created' | 'failed' | 'uncertain'
  message: string
  pull_request_url: string | null
  updated_at: string
}

function draftPrPath(owner: string, repository: string, issueNumber: number) {
  return `/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/issues/${issueNumber}/draft-pr`
}

export function getDraftPrSettings(): Promise<DraftPrSettings> {
  return request('/api/github/draft-pr/status')
}

export function getDraftPr(owner: string, repository: string, issueNumber: number): Promise<DraftPrAttempt | null> {
  return request(draftPrPath(owner, repository, issueNumber))
}

export function getDraftPrAttempts(owner: string, repository: string, issueNumber: number): Promise<DraftPrAttempt[]> {
  return request(`${draftPrPath(owner, repository, issueNumber)}/attempts`)
}

export function createDraftPr(owner: string, repository: string, issueNumber: number, proposalId: string): Promise<DraftPrAttempt> {
  return request(draftPrPath(owner, repository, issueNumber), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proposal_id: proposalId, confirm_repository: `${owner}/${repository}`, confirm_issue_number: issueNumber }),
  })
}

export interface SandboxRun {
  id: string
  proposal_id: string
  status: 'queued' | 'running' | 'passed' | 'failed' | 'no_tests' | 'rejected' | 'timeout' | 'error'
  commit_sha: string | null
  proposal_base_verified: boolean
  output: string | null
  stale: boolean
}

export function getSandboxStatus(): Promise<{ worker_online: boolean; unlocked: boolean }> {
  return request('/api/sandbox/status')
}

export function unlockSandbox(code: string): Promise<{ unlocked: boolean }> {
  return request('/api/sandbox/unlock', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code }),
  })
}

export function startSandboxRun(
  owner: string, repository: string, issueNumber: number, proposalId: string,
): Promise<{ id: string }> {
  return request(`/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/issues/${issueNumber}/sandbox/runs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proposal_id: proposalId }),
  })
}

export function getSandboxRun(
  owner: string, repository: string, issueNumber: number, id: string,
): Promise<SandboxRun> {
  return request(`/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/issues/${issueNumber}/sandbox/runs/${encodeURIComponent(id)}`)
}

export interface InstalledRepository extends Repository {
  id: number
}

const installedRepositoriesPageSize = 100

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    credentials: 'same-origin',
    ...init,
  })
  if (!response.ok) {
    const result = await response.json().catch(() => null) as { detail?: string } | null
    throw new Error(result?.detail ?? `Request failed (${response.status}).`)
  }
  return response.json() as Promise<T>
}

export function getRepository(owner: string, repository: string): Promise<Repository> {
  return request(`/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}`)
}

export function getIssues(
  owner: string,
  repository: string,
  state: IssueState,
): Promise<Issue[]> {
  const query = new URLSearchParams({ state, per_page: '30' })
  return request(
    `/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/issues?${query}`,
  )
}

function issueAnalysisPath(owner: string, repository: string, issueNumber: number) {
  return `/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/issues/${issueNumber}/analysis`
}

function issueProposalsPath(owner: string, repository: string, issueNumber: number) {
  return `/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/issues/${issueNumber}/proposals`
}

function issueValidationsPath(owner: string, repository: string, issueNumber: number) {
  return `/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/issues/${issueNumber}/validations`
}

export function getLatestValidations(
  owner: string,
  repository: string,
  issueNumber: number,
): Promise<ValidationArtifacts | null> {
  return request(`${issueValidationsPath(owner, repository, issueNumber)}/latest`)
}

export function generateValidation(
  owner: string,
  repository: string,
  issueNumber: number,
  proposalId: string,
  kind: 'tests',
): Promise<ValidationArtifact<TestDraft>>
export function generateValidation(
  owner: string,
  repository: string,
  issueNumber: number,
  proposalId: string,
  kind: 'review',
): Promise<ValidationArtifact<CodeReview>>
export function generateValidation(
  owner: string,
  repository: string,
  issueNumber: number,
  proposalId: string,
  kind: 'tests' | 'review',
): Promise<ValidationArtifact<TestDraft> | ValidationArtifact<CodeReview>> {
  return request(`${issueValidationsPath(owner, repository, issueNumber)}/${kind}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proposal_id: proposalId }),
  })
}

export function analyzeTestOutput(
  owner: string,
  repository: string,
  issueNumber: number,
  proposalId: string,
  testOutput: string,
): Promise<DebugResult> {
  return request(`${issueValidationsPath(owner, repository, issueNumber)}/debug`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proposal_id: proposalId, test_output: testOutput }),
  })
}

export function getRepositorySourceFiles(
  owner: string,
  repository: string,
): Promise<RepositorySourceFiles> {
  return request(
    `/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/source-files`,
  )
}

export function searchRepositorySource(
  owner: string,
  repository: string,
  query: string,
  offset: number,
): Promise<SourceSearchResult> {
  return request(
    `/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/source-search`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, offset }),
    },
  )
}

function semanticIndexPath(owner: string, repository: string) {
  return `/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/semantic-index`
}

export function getSemanticIndex(owner: string, repository: string): Promise<SemanticIndex | null> {
  return request(semanticIndexPath(owner, repository))
}

export function startSemanticIndex(owner: string, repository: string): Promise<{ id: string }> {
  return request(semanticIndexPath(owner, repository), { method: 'POST' })
}

export function getSemanticIndexJob(owner: string, repository: string, id: string): Promise<SemanticIndexJob> {
  return request(`${semanticIndexPath(owner, repository)}/jobs/${encodeURIComponent(id)}`)
}

export function deleteSemanticIndex(owner: string, repository: string): Promise<{ deleted: boolean }> {
  return request(semanticIndexPath(owner, repository), { method: 'DELETE' })
}

export function searchSemanticIndex(owner: string, repository: string, query: string): Promise<SemanticSearchResult> {
  return request(`/api/repositories/${encodeURIComponent(owner)}/${encodeURIComponent(repository)}/semantic-search`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query }),
  })
}

export function getLatestCodeProposal(
  owner: string,
  repository: string,
  issueNumber: number,
): Promise<CodeProposal | null> {
  return request(`${issueProposalsPath(owner, repository, issueNumber)}/latest`)
}

export function generateCodeProposal(
  owner: string,
  repository: string,
  issueNumber: number,
  filePaths: string[],
  newFilePaths: string[],
): Promise<CodeProposal> {
  return request(issueProposalsPath(owner, repository, issueNumber), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ file_paths: filePaths, new_file_paths: newFilePaths }),
  })
}

export function getIssueAnalysis(
  owner: string,
  repository: string,
  issueNumber: number,
): Promise<IssueAnalysis | null> {
  return request(issueAnalysisPath(owner, repository, issueNumber))
}

export function analyzeIssue(
  owner: string,
  repository: string,
  issueNumber: number,
): Promise<IssueAnalysis> {
  return request(issueAnalysisPath(owner, repository, issueNumber), { method: 'POST' })
}

export function saveIssueAnalysis(
  owner: string,
  repository: string,
  issueNumber: number,
  analysis: IssueAnalysisUpdate,
): Promise<IssueAnalysis> {
  return request(issueAnalysisPath(owner, repository, issueNumber), {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(analysis),
  })
}

export function getGitHubStatus(): Promise<GitHubStatus> {
  return request('/api/github/status')
}

export function getAiStatus(): Promise<AiStatus> {
  return request('/api/ai/status')
}

export function startGitHubInstall(): Promise<{ installation_url: string }> {
  return request('/api/github/install')
}

export async function getInstalledRepositories(): Promise<InstalledRepository[]> {
  const repositories: InstalledRepository[] = []
  for (let page = 1; ; page += 1) {
    const pageRepositories = await request<InstalledRepository[]>(
      `/api/github/repositories?page=${page}`,
    )
    repositories.push(...pageRepositories)
    if (pageRepositories.length < installedRepositoriesPageSize) {
      return repositories
    }
  }
}

export function completeGitHubInstall(installationId: number): Promise<{ connected: boolean }> {
  return request('/api/github/complete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ installation_id: installationId }),
  })
}
