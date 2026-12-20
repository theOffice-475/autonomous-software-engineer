import { useEffect, useRef, useState } from 'react'
import type { CSSProperties, FormEvent } from 'react'
import {
  analyzeIssue,
  analyzeTestOutput,
  completeGitHubInstall,
  createDraftPr,
  deleteSemanticIndex,
  generateCodeProposal,
  generateValidation,
  getAiStatus,
  getGitHubStatus,
  getDraftPr,
  getDraftPrAttempts,
  getDraftPrSettings,
  getLatestCodeProposal,
  getLatestValidations,
  getIssueAnalysis,
  getIssues,
  getInstalledRepositories,
  getRepository,
  getRepositorySourceFiles,
  getSandboxRun,
  getSandboxStatus,
  getSemanticIndex,
  getSemanticIndexJob,
  saveIssueAnalysis,
  searchRepositorySource,
  searchSemanticIndex,
  startGitHubInstall,
  startSandboxRun,
  startSemanticIndex,
  unlockSandbox,
} from './api'
import type {
  GitHubStatus,
  AiStatus,
  InstalledRepository,
  CodeProposal,
  DebugResult,
  DraftPrAttempt,
  DraftPrSettings,
  IssueAnalysis,
  Issue,
  IssueState,
  Repository,
  RepositorySourceFile,
  SourceSearchResult,
  SandboxRun,
  SemanticIndex,
  SemanticSearchResult,
  ValidationArtifacts,
} from './api'

const issueStates: IssueState[] = ['open', 'closed', 'all']
const MAX_SELECTABLE_FILES = 5

type PlanDraft = {
  summary: string
  requirements: string
  acceptanceCriteria: string
  implementationPlan: string
  risks: string
  assumptions: string
  status: 'draft' | 'reviewed'
  updatedAt: string
}

type PlanField = 'summary' | 'requirements' | 'acceptanceCriteria' | 'implementationPlan' | 'risks' | 'assumptions'

function planFromAnalysis(analysis: IssueAnalysis): PlanDraft {
  return {
    summary: analysis.summary,
    requirements: analysis.requirements.join('\n'),
    acceptanceCriteria: analysis.acceptance_criteria.join('\n'),
    implementationPlan: analysis.implementation_steps
      .map((step, index) => `${index + 1}. ${step}`)
      .join('\n'),
    risks: analysis.risks.join('\n'),
    assumptions: analysis.assumptions.join('\n'),
    status: analysis.status,
    updatedAt: analysis.updated_at,
  }
}

function linesToList(value: string) {
  return value
    .split('\n')
    .map((line) => line.replace(/^\s*(?:[-*]|\d+[.)])\s*/, '').trim())
    .filter(Boolean)
}

function planFromStoredDraft(value: unknown): PlanDraft | null {
  if (
    typeof value === 'object' &&
    value !== null &&
    'summary' in value &&
    typeof value.summary === 'string' &&
    'requirements' in value &&
    typeof value.requirements === 'string' &&
    'acceptanceCriteria' in value &&
    typeof value.acceptanceCriteria === 'string' &&
    'implementationPlan' in value &&
    typeof value.implementationPlan === 'string' &&
    'status' in value &&
    (value.status === 'draft' || value.status === 'reviewed') &&
    'updatedAt' in value &&
    typeof value.updatedAt === 'string'
  ) {
    const risks = 'risks' in value ? value.risks : ''
    const assumptions = 'assumptions' in value ? value.assumptions : ''
    if (typeof risks !== 'string' || typeof assumptions !== 'string') return null
    return {
      summary: value.summary,
      requirements: value.requirements,
      acceptanceCriteria: value.acceptanceCriteria,
      implementationPlan: value.implementationPlan,
      risks,
      assumptions,
      status: value.status,
      updatedAt: value.updatedAt,
    }
  }
  return null
}

function App() {
  const [githubCallbackStatus] = useState(
    () => new URLSearchParams(window.location.search).get('github'),
  )
  const [repositoryInput, setRepositoryInput] = useState('')
  const [repository, setRepository] = useState<Repository | null>(null)
  const [issues, setIssues] = useState<Issue[]>([])
  const [selectedIssue, setSelectedIssue] = useState<Issue | null>(null)
  const [planDraft, setPlanDraft] = useState<PlanDraft | null>(null)
  const [planMessage, setPlanMessage] = useState<string | null>(null)
  const [planError, setPlanError] = useState<string | null>(null)
  const [isAnalyzingIssue, setIsAnalyzingIssue] = useState(false)
  const [isSavingPlan, setIsSavingPlan] = useState(false)
  const [sourceFiles, setSourceFiles] = useState<RepositorySourceFile[]>([])
  const [sourceFilesLoaded, setSourceFilesLoaded] = useState(false)
  const [sourceFilesTruncated, setSourceFilesTruncated] = useState(false)
  const [selectedSourceFiles, setSelectedSourceFiles] = useState<string[]>([])
  const [newSourcePaths, setNewSourcePaths] = useState('')
  const [isLoadingSourceFiles, setIsLoadingSourceFiles] = useState(false)
  const [sourceFilesError, setSourceFilesError] = useState<string | null>(null)
  const [sourceQuery, setSourceQuery] = useState('')
  const [sourceSearchResult, setSourceSearchResult] = useState<SourceSearchResult | null>(null)
  const [sourceSearchOffset, setSourceSearchOffset] = useState(0)
  const [isSearchingSource, setIsSearchingSource] = useState(false)
  const [sourceSearchError, setSourceSearchError] = useState<string | null>(null)
  const [semanticIndex, setSemanticIndex] = useState<SemanticIndex | null>(null)
  const [semanticQuery, setSemanticQuery] = useState('')
  const [semanticResults, setSemanticResults] = useState<SemanticSearchResult | null>(null)
  const [semanticAction, setSemanticAction] = useState<'index' | 'search' | 'delete' | null>(null)
  const [semanticMessage, setSemanticMessage] = useState<string | null>(null)
  const [semanticError, setSemanticError] = useState<string | null>(null)
  const [codeProposal, setCodeProposal] = useState<CodeProposal | null>(null)
  const [isGeneratingProposal, setIsGeneratingProposal] = useState(false)
  const [proposalError, setProposalError] = useState<string | null>(null)
  const [validationArtifacts, setValidationArtifacts] = useState<ValidationArtifacts | null>(null)
  const [validationAction, setValidationAction] = useState<'tests' | 'review' | 'debug' | null>(null)
  const [validationError, setValidationError] = useState<string | null>(null)
  const [testOutput, setTestOutput] = useState('')
  const [debugResult, setDebugResult] = useState<DebugResult | null>(null)
  const [sandboxOnline, setSandboxOnline] = useState<boolean | null>(null)
  const [sandboxUnlocked, setSandboxUnlocked] = useState(false)
  const [sandboxCode, setSandboxCode] = useState('')
  const [sandboxUnlocking, setSandboxUnlocking] = useState(false)
  const [sandboxStatusError, setSandboxStatusError] = useState<string | null>(null)
  const [sandboxRunning, setSandboxRunning] = useState(false)
  const [sandboxError, setSandboxError] = useState<string | null>(null)
  const [sandboxRun, setSandboxRun] = useState<SandboxRun | null>(null)
  const [draftPrSettings, setDraftPrSettings] = useState<DraftPrSettings | null>(null)
  const [draftPrSettingsError, setDraftPrSettingsError] = useState<string | null>(null)
  const [draftPrAttempt, setDraftPrAttempt] = useState<DraftPrAttempt | null>(null)
  const [draftPrHistory, setDraftPrHistory] = useState<DraftPrAttempt[]>([])
  const [draftPrHistoryLoaded, setDraftPrHistoryLoaded] = useState(false)
  const [draftPrHistoryError, setDraftPrHistoryError] = useState<string | null>(null)
  const [draftPrLoaded, setDraftPrLoaded] = useState(false)
  const [draftPrError, setDraftPrError] = useState<string | null>(null)
  const [draftPrConfirming, setDraftPrConfirming] = useState(false)
  const [draftPrConfirmation, setDraftPrConfirmation] = useState('')
  const [isCreatingPr, setIsCreatingPr] = useState(false)
  const isBusyWithProposal = isGeneratingProposal || validationAction !== null || sandboxRunning || isCreatingPr
  const issueSelectionRequest = useRef(0)
  const planRevisionRequest = useRef(0)
  const semanticRepositoryRequest = useRef(0)
  const semanticIndexRevision = useRef(0)
  useEffect(() => {
    if (!codeProposal) return
    let active = true
    async function checkWorker() {
      try {
        const status = await getSandboxStatus()
        if (active) {
          setSandboxOnline(status.worker_online)
          setSandboxUnlocked(status.unlocked)
          setSandboxStatusError(null)
        }
      } catch {
        if (active) {
          setSandboxOnline(null)
          setSandboxStatusError('Sandbox worker status could not be loaded.')
        }
      }
    }
    void checkWorker()
    const timer = window.setInterval(() => void checkWorker(), 5000)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [codeProposal])
  const [state, setState] = useState<IssueState>('open')
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [githubStatus, setGitHubStatus] = useState<GitHubStatus | null>(null)
  const [aiStatus, setAiStatus] = useState<AiStatus | null>(null)
  const [aiStatusError, setAiStatusError] = useState<string | null>(null)
  const [installedRepositories, setInstalledRepositories] = useState<InstalledRepository[]>([])
  const [selectedInstalledRepository, setSelectedInstalledRepository] = useState('')
  const [installationReference, setInstallationReference] = useState('')
  const [githubMessage, setGitHubMessage] = useState<string | null>(() => {
    if (githubCallbackStatus === 'connected') {
      return 'GitHub connected. Choose one of your installed repositories.'
    }
    if (githubCallbackStatus === 'cancelled') {
      return 'GitHub installation was cancelled.'
    }
    if (githubCallbackStatus === 'expired') {
      return 'GitHub connection timed out. Start again and finish installation within 30 minutes.'
    }
    if (githubCallbackStatus === 'retry') {
      return 'GitHub connection could not be verified. Start the connection again in this browser.'
    }
    return null
  })
  const [isConnecting, setIsConnecting] = useState(false)
  const [isCompletingInstall, setIsCompletingInstall] = useState(false)

  useEffect(() => {
    if (githubCallbackStatus) {
      window.history.replaceState({}, '', window.location.pathname)
    }

    void (async () => {
      try {
        const status = await getGitHubStatus()
        setGitHubStatus(status)
        if (status.connected) {
          setInstalledRepositories(await getInstalledRepositories())
        }
      } catch (requestError) {
        setGitHubMessage(
          requestError instanceof Error
            ? requestError.message
            : 'GitHub connection status could not be loaded.',
        )
      }
    })()
  }, [githubCallbackStatus])

  useEffect(() => {
    void getAiStatus()
      .then(setAiStatus)
      .catch((requestError: unknown) => {
        setAiStatusError(
          requestError instanceof Error
            ? `AI settings status could not be loaded: ${requestError.message}`
            : 'AI settings status could not be loaded.',
        )
      })
  }, [])

  useEffect(() => {
    void getDraftPrSettings()
      .then(setDraftPrSettings)
      .catch((requestError: unknown) => setDraftPrSettingsError(
        requestError instanceof Error ? requestError.message : 'Draft PR settings could not be loaded.',
      ))
  }, [])

  async function connectGitHub() {
    setIsConnecting(true)
    setGitHubMessage(null)
    try {
      const { installation_url: installationUrl } = await startGitHubInstall()
      window.location.assign(installationUrl)
    } catch (requestError) {
      setGitHubMessage(
        requestError instanceof Error
          ? requestError.message
          : 'GitHub installation could not be started.',
      )
      setIsConnecting(false)
    }
  }

  async function completeExistingInstallation() {
    const match = installationReference.trim().match(/(?:^|\/)(\d+)\/?$/)
    if (!match || !Number.isSafeInteger(Number(match[1])) || Number(match[1]) < 1) {
      setGitHubMessage('Paste the installation ID or the full GitHub installation URL.')
      return
    }

    setIsCompletingInstall(true)
    setGitHubMessage(null)
    try {
      await completeGitHubInstall(Number(match[1]))
      const status = await getGitHubStatus()
      setGitHubStatus(status)
      setInstalledRepositories(await getInstalledRepositories())
      setInstallationReference('')
      setGitHubMessage('GitHub connected. Choose one of your installed repositories.')
    } catch (requestError) {
      setGitHubMessage(
        requestError instanceof Error
          ? requestError.message
          : 'The existing GitHub installation could not be connected.',
      )
    } finally {
      setIsCompletingInstall(false)
    }
  }

  async function loadRepositoryByName(
    owner: string,
    name: string,
    selectedState: IssueState = state,
  ) {
    issueSelectionRequest.current += 1
    const semanticRequestId = ++semanticRepositoryRequest.current
    setSemanticIndex(null)
    setSemanticResults(null)
    setSemanticAction(null)
    setSemanticMessage(null)
    setSemanticError(null)
    setIsLoading(true)
    setError(null)
    try {
      const [nextRepository, nextIssues] = await Promise.all([
        getRepository(owner, name),
        getIssues(owner, name, selectedState),
      ])
      setRepository(nextRepository)
      setIssues(nextIssues)
      setSelectedIssue(null)
      setPlanDraft(null)
      setPlanMessage(null)
      setPlanError(null)
      setSourceFiles([])
      setSourceFilesLoaded(false)
      setSelectedSourceFiles([])
      setNewSourcePaths('')
      setCodeProposal(null)
      setSourceFilesError(null)
      setProposalError(null)
      setIsAnalyzingIssue(false)
      setIsSavingPlan(false)
      setIsGeneratingProposal(false)
      setState(selectedState)
      const indexRevision = ++semanticIndexRevision.current
      void getSemanticIndex(owner, name)
        .then((index) => {
          if (semanticRequestId === semanticRepositoryRequest.current && indexRevision === semanticIndexRevision.current) setSemanticIndex(index)
        })
        .catch((requestError: unknown) => {
          if (semanticRequestId === semanticRepositoryRequest.current && indexRevision === semanticIndexRevision.current) {
            setSemanticError(requestError instanceof Error ? requestError.message : 'Local index status could not be loaded.')
          }
        })
    } catch (requestError) {
      setRepository(null)
      setIssues([])
      setError(
        requestError instanceof Error
          ? requestError.message
          : 'The repository could not be loaded.',
      )
    } finally {
      setIsLoading(false)
    }
  }

  async function loadRepository(
    event: FormEvent<HTMLFormElement>,
  ) {
    event.preventDefault()
    const match = repositoryInput.trim().match(
      /^(?:https:\/\/github\.com\/)?([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)\/?$/,
    )

    if (!match || match[1] === '.' || match[1] === '..' || match[2] === '.' || match[2] === '..') {
      setError('Enter a GitHub repository as owner/repository.')
      return
    }

    void loadRepositoryByName(match[1], match[2])
  }

  async function changeIssueState(nextState: IssueState) {
    if (!repository) return
    issueSelectionRequest.current += 1
    const [owner, name] = repository.full_name.split('/')
    setIsLoading(true)
    setError(null)
    try {
      setIssues(await getIssues(owner, name, nextState))
      setSelectedIssue(null)
      setPlanDraft(null)
      setPlanMessage(null)
      setPlanError(null)
      setSourceFiles([])
      setSourceFilesLoaded(false)
      setSelectedSourceFiles([])
      setNewSourcePaths('')
      setCodeProposal(null)
      setSourceFilesError(null)
      setProposalError(null)
      setIsAnalyzingIssue(false)
      setIsSavingPlan(false)
      setIsGeneratingProposal(false)
      setState(nextState)
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : 'Issues could not be loaded.',
      )
    } finally {
      setIsLoading(false)
    }
  }

  async function loadInstalledRepository(fullName: string) {
    setSelectedInstalledRepository(fullName)
    setRepositoryInput(fullName)
    const [owner, name] = fullName.split('/')
    await loadRepositoryByName(owner, name)
  }

  function planStorageKey(repositoryName: string, issue: Issue) {
    return `forge:plan:${repositoryName}#${issue.number}`
  }

  function selectIssue(issue: Issue) {
    if (!repository) return
    const requestId = ++issueSelectionRequest.current
    const planRequestId = ++planRevisionRequest.current
    setSelectedIssue(issue)
    setPlanMessage(null)
    setPlanError(null)
    setIsAnalyzingIssue(false)
    setIsSavingPlan(false)
    setIsGeneratingProposal(false)
    setSourceFiles([])
    setSourceFilesLoaded(false)
    setSourceFilesTruncated(false)
    setSelectedSourceFiles([])
    setNewSourcePaths('')
    setIsLoadingSourceFiles(false)
    setSourceFilesError(null)
    setSourceQuery(issue.title.slice(0, 200))
    setSourceSearchResult(null)
    setSourceSearchOffset(0)
    setIsSearchingSource(false)
    setSourceSearchError(null)
    setSemanticQuery(issue.title.slice(0, 200))
    setSemanticResults(null)
    setCodeProposal(null)
    setValidationArtifacts(null)
    setValidationAction(null)
    setValidationError(null)
    setTestOutput('')
    setDebugResult(null)
    setSandboxRun(null)
    setSandboxError(null)
    setSandboxRunning(false)
    setDraftPrAttempt(null)
    setDraftPrHistory([])
    setDraftPrHistoryLoaded(false)
    setDraftPrHistoryError(null)
    setDraftPrLoaded(false)
    setDraftPrError(null)
    setDraftPrConfirming(false)
    setDraftPrConfirmation('')
    setIsCreatingPr(false)
    setProposalError(null)
    setPlanDraft({
      summary: issue.title,
      requirements: issue.body ?? '',
      acceptanceCriteria: '',
      implementationPlan: [
        '1. Inspect the relevant implementation and existing tests.',
        '2. Make the smallest change that satisfies the agreed requirements.',
        '3. Add or update tests for expected behavior and edge cases.',
      ].join('\n'),
      risks: '',
      assumptions: '',
      status: 'draft',
      updatedAt: '',
    })

    try {
      const savedPlan = localStorage.getItem(planStorageKey(repository.full_name, issue))
      if (savedPlan) {
        const storedPlan = planFromStoredDraft(JSON.parse(savedPlan))
        if (storedPlan) {
          setPlanDraft(storedPlan)
        } else {
          setPlanError('The saved plan has an invalid format. Review the fields and save a new draft.')
        }
      }
    } catch {
      setPlanError('The saved plan could not be read from this browser.')
    }

    const [owner, name] = repository.full_name.split('/')
    void getDraftPrAttempts(owner, name, issue.number)
      .then((attempts) => {
        if (requestId === issueSelectionRequest.current) {
          setDraftPrHistory(attempts)
          setDraftPrHistoryLoaded(true)
        }
      })
      .catch((requestError: unknown) => {
        if (requestId === issueSelectionRequest.current) {
          setDraftPrHistoryError(requestError instanceof Error ? requestError.message : 'Draft PR history could not be loaded.')
        }
      })
    void getIssueAnalysis(owner, name, issue.number)
      .then((analysis) => {
        if (
          analysis &&
          requestId === issueSelectionRequest.current &&
          planRequestId === planRevisionRequest.current
        ) {
          setPlanDraft(planFromAnalysis(analysis))
        }
      })
      .catch((requestError) => {
        if (
          requestId === issueSelectionRequest.current &&
          planRequestId === planRevisionRequest.current
        ) {
          setPlanError(
            requestError instanceof Error
              ? `Saved plan could not be loaded: ${requestError.message}`
              : 'Saved plan could not be loaded.',
          )
        }
      })

    void getLatestCodeProposal(owner, name, issue.number)
      .then((proposal) => {
        if (
          requestId === issueSelectionRequest.current &&
          planRequestId === planRevisionRequest.current
        ) {
          setCodeProposal(proposal)
          if (proposal) {
            if (proposal.has_pr_content) {
              void getDraftPr(owner, name, issue.number)
                .then((attempt) => {
                  if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
                    setDraftPrAttempt((current) => current?.proposal_id === proposal.proposal_id ? current : attempt)
                    setDraftPrLoaded(true)
                  }
                })
                .catch((requestError: unknown) => {
                  if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
                    setDraftPrError(requestError instanceof Error ? requestError.message : 'Draft PR status could not be loaded.')
                  }
                })
            }
            void getLatestValidations(owner, name, issue.number)
              .then((artifacts) => {
                if (
                  requestId === issueSelectionRequest.current &&
                  planRequestId === planRevisionRequest.current &&
                  artifacts?.proposal_id === proposal.proposal_id
                ) setValidationArtifacts((current) =>
                  current?.proposal_id === artifacts.proposal_id
                    ? {
                        ...artifacts,
                        tests: current.tests ?? artifacts.tests,
                        review: current.review ?? artifacts.review,
                      }
                    : artifacts,
                )
              })
              .catch((requestError: unknown) => {
                if (
                  requestId === issueSelectionRequest.current &&
                  planRequestId === planRevisionRequest.current
                ) setValidationError(
                  requestError instanceof Error
                    ? `Saved validation results could not be loaded: ${requestError.message}`
                    : 'Saved validation results could not be loaded.',
                )
              })
          }
        }
      })
      .catch((requestError) => {
        if (
          requestId === issueSelectionRequest.current &&
          planRequestId === planRevisionRequest.current
        ) {
          setProposalError(
            requestError instanceof Error
              ? `Saved proposal could not be loaded: ${requestError.message}`
              : 'Saved proposal could not be loaded.',
          )
        }
      })
  }

  function updatePlanField(field: PlanField, value: string) {
    planRevisionRequest.current += 1
    setPlanDraft((current) => current ? { ...current, [field]: value, status: 'draft' } : current)
    setCodeProposal(null)
    setValidationArtifacts(null)
    setValidationError(null)
    setTestOutput('')
    setDebugResult(null)
    setSandboxRun(null)
    setSandboxError(null)
    setSandboxRunning(false)
    setDraftPrAttempt(null)
    setDraftPrLoaded(false)
    setDraftPrError(null)
    setDraftPrConfirming(false)
    setDraftPrConfirmation('')
    setIsCreatingPr(false)
    setProposalError(null)
    setPlanMessage(null)
    setPlanError(null)
  }

  async function savePlan(status: PlanDraft['status']) {
    if (!repository || !selectedIssue || !planDraft) return
    if (
      status === 'reviewed' &&
      (!planDraft.summary.trim() ||
        !planDraft.requirements.trim() ||
        !planDraft.implementationPlan.trim())
    ) {
      setPlanError('Add a summary, requirements, and implementation plan before marking this reviewed.')
      setPlanMessage(null)
      return
    }

    const [owner, name] = repository.full_name.split('/')
    const selectionId = issueSelectionRequest.current
    const planRequestId = ++planRevisionRequest.current
    setIsSavingPlan(true)
    setPlanError(null)
    setPlanMessage(null)
    try {
      const savedPlan = await saveIssueAnalysis(owner, name, selectedIssue.number, {
        summary: planDraft.summary,
        requirements: linesToList(planDraft.requirements),
        acceptance_criteria: linesToList(planDraft.acceptanceCriteria),
        implementation_steps: linesToList(planDraft.implementationPlan),
        risks: linesToList(planDraft.risks),
        assumptions: linesToList(planDraft.assumptions),
        status,
      })
      if (
        selectionId === issueSelectionRequest.current &&
        planRequestId === planRevisionRequest.current
      ) {
        setPlanDraft(planFromAnalysis(savedPlan))
        setCodeProposal(null)
        setPlanMessage(
          status === 'reviewed'
            ? 'Plan marked reviewed and saved to the workflow database.'
            : 'Draft saved to the workflow database.',
        )
      }
    } catch (requestError) {
      if (
        selectionId === issueSelectionRequest.current &&
        planRequestId === planRevisionRequest.current
      ) {
        setPlanError(
          requestError instanceof Error
            ? requestError.message
            : 'The plan could not be saved to the workflow database.',
        )
      }
    } finally {
      setIsSavingPlan(false)
    }
  }

  async function analyzeSelectedIssue() {
    if (!repository || !selectedIssue) return
    const [owner, name] = repository.full_name.split('/')
    const selectionId = issueSelectionRequest.current
    const planRequestId = ++planRevisionRequest.current
    setIsAnalyzingIssue(true)
    setPlanError(null)
    setPlanMessage(null)
    try {
      const analysis = await analyzeIssue(owner, name, selectedIssue.number)
      if (
        selectionId === issueSelectionRequest.current &&
        planRequestId === planRevisionRequest.current
      ) {
        setPlanDraft(planFromAnalysis(analysis))
        setCodeProposal(null)
        setPlanMessage('AI analysis saved as a draft. Review every field before marking it reviewed.')
      }
    } catch (requestError) {
      if (
        selectionId === issueSelectionRequest.current &&
        planRequestId === planRevisionRequest.current
      ) {
        setPlanError(
          requestError instanceof Error
            ? requestError.message
            : 'The issue could not be analyzed.',
        )
      }
    } finally {
      if (
        selectionId === issueSelectionRequest.current &&
        planRequestId === planRevisionRequest.current
      ) {
        setIsAnalyzingIssue(false)
      }
    }
  }

  async function loadSourceFiles() {
    if (!repository) return
    const [owner, name] = repository.full_name.split('/')
    const requestId = issueSelectionRequest.current
    setIsLoadingSourceFiles(true)
    setSourceFiles([])
    setSourceFilesLoaded(false)
    setSelectedSourceFiles([])
    setSourceFilesTruncated(false)
    setSourceFilesError(null)
    setSourceSearchResult(null)
    setSourceSearchError(null)
    try {
      const result = await getRepositorySourceFiles(owner, name)
      if (requestId === issueSelectionRequest.current) {
        setSourceFiles(result.files)
        setSourceFilesLoaded(true)
        setSourceFilesTruncated(result.truncated)
        setSelectedSourceFiles([])
      }
    } catch (requestError) {
      if (requestId === issueSelectionRequest.current) {
        setSourceFilesError(
          requestError instanceof Error
            ? requestError.message
            : 'Repository source files could not be loaded.',
        )
      }
    } finally {
      if (requestId === issueSelectionRequest.current) {
        setIsLoadingSourceFiles(false)
      }
    }
  }

  async function searchSourceFiles(offset: number) {
    if (!repository) return
    const [owner, name] = repository.full_name.split('/')
    const requestId = issueSelectionRequest.current
    setIsSearchingSource(true)
    setSourceSearchError(null)
    setSourceSearchResult(null)
    try {
      const result = await searchRepositorySource(owner, name, sourceQuery, offset)
      if (requestId === issueSelectionRequest.current) {
        setSourceSearchOffset(offset)
        setSourceSearchResult(result)
      }
    } catch (requestError) {
      if (requestId === issueSelectionRequest.current) {
        setSourceSearchError(
          requestError instanceof Error
            ? requestError.message
            : 'Repository source search failed.',
        )
      }
    } finally {
      if (requestId === issueSelectionRequest.current) {
        setIsSearchingSource(false)
      }
    }
  }

  async function buildSemanticIndex() {
    if (!repository) return
    const [owner, name] = repository.full_name.split('/')
    const requestId = semanticRepositoryRequest.current
    semanticIndexRevision.current += 1
    const current = () => requestId === semanticRepositoryRequest.current
    setSemanticAction('index')
    setSemanticError(null)
    setSemanticResults(null)
    setSemanticMessage('Preparing index…')
    try {
      const { id } = await startSemanticIndex(owner, name)
      const deadline = Date.now() + 600000
      while (current() && Date.now() < deadline) {
        const job = await getSemanticIndexJob(owner, name, id)
        if (!current()) return
        setSemanticMessage(job.message)
        if (job.status === 'error') {
          setSemanticError(job.message)
          return
        }
        if (job.status === 'complete') {
          setSemanticIndex(job.index)
          return
        }
        await new Promise((resolve) => window.setTimeout(resolve, 2000))
      }
      if (current()) setSemanticError('Indexing is still running. Reload this repository later to check the index.')
    } catch (requestError) {
      if (current()) setSemanticError(requestError instanceof Error ? requestError.message : 'Local indexing failed.')
    } finally {
      if (current()) setSemanticAction(null)
    }
  }

  async function runSemanticSearch() {
    if (!repository || !semanticQuery.trim()) return
    const [owner, name] = repository.full_name.split('/')
    const requestId = semanticRepositoryRequest.current
    const issueId = issueSelectionRequest.current
    setSemanticAction('search')
    setSemanticError(null)
    setSemanticResults(null)
    try {
      const result = await searchSemanticIndex(owner, name, semanticQuery.trim())
      if (requestId === semanticRepositoryRequest.current && issueId === issueSelectionRequest.current) {
        setSemanticResults(result)
        setSemanticIndex(result.index)
      }
    } catch (requestError) {
      if (requestId === semanticRepositoryRequest.current && issueId === issueSelectionRequest.current) {
        setSemanticError(requestError instanceof Error ? requestError.message : 'Semantic search failed.')
      }
    } finally {
      if (requestId === semanticRepositoryRequest.current) setSemanticAction(null)
    }
  }

  async function removeSemanticIndex() {
    if (!repository) return
    const [owner, name] = repository.full_name.split('/')
    const requestId = semanticRepositoryRequest.current
    semanticIndexRevision.current += 1
    setSemanticAction('delete')
    setSemanticError(null)
    try {
      await deleteSemanticIndex(owner, name)
      if (requestId === semanticRepositoryRequest.current) {
        setSemanticIndex(null)
        setSemanticResults(null)
        setSemanticMessage('Local index deleted.')
      }
    } catch (requestError) {
      if (requestId === semanticRepositoryRequest.current) {
        setSemanticError(requestError instanceof Error ? requestError.message : 'Local index could not be deleted.')
      }
    } finally {
      if (requestId === semanticRepositoryRequest.current) setSemanticAction(null)
    }
  }

  async function createCodeProposal() {
    if (!repository || !selectedIssue || selectedSourceFiles.length === 0) return
    const [owner, name] = repository.full_name.split('/')
    const requestId = issueSelectionRequest.current
    const planRequestId = ++planRevisionRequest.current
    setIsGeneratingProposal(true)
    setProposalError(null)
    setPlanError(null)
    try {
      const proposal = await generateCodeProposal(
        owner,
        name,
        selectedIssue.number,
        selectedSourceFiles,
        newSourcePaths.split('\n').map((path) => path.trim()).filter(Boolean),
      )
      if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
        setCodeProposal(proposal)
        setValidationArtifacts(null)
        setValidationError(null)
        setTestOutput('')
        setDebugResult(null)
        setSandboxRun(null)
        setSandboxError(null)
        setDraftPrAttempt(null)
        setDraftPrLoaded(true)
        setDraftPrError(null)
        setDraftPrConfirming(false)
        setDraftPrConfirmation('')
      }
    } catch (requestError) {
      if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
        setProposalError(
          requestError instanceof Error
            ? requestError.message
            : 'A code proposal could not be generated.',
        )
      }
    } finally {
      if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
        setIsGeneratingProposal(false)
      }
    }
  }

  async function runValidation(kind: 'tests' | 'review' | 'debug') {
    if (!repository || !selectedIssue || !codeProposal) return
    const [owner, name] = repository.full_name.split('/')
    const requestId = issueSelectionRequest.current
    const planRequestId = planRevisionRequest.current
    const proposalId = codeProposal.proposal_id
    setValidationAction(kind)
    setValidationError(null)
    if (kind === 'debug') setDebugResult(null)
    try {
      if (kind === 'tests') {
        const tests = await generateValidation(owner, name, selectedIssue.number, proposalId, 'tests')
        if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
          setValidationArtifacts((current) => ({
            proposal_id: proposalId,
            tests,
            review: current?.proposal_id === proposalId ? current.review : null,
          }))
        }
      } else if (kind === 'review') {
        const review = await generateValidation(owner, name, selectedIssue.number, proposalId, 'review')
        if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
          setValidationArtifacts((current) => ({
            proposal_id: proposalId,
            tests: current?.proposal_id === proposalId ? current.tests : null,
            review,
          }))
        }
      } else {
        const result = await analyzeTestOutput(owner, name, selectedIssue.number, proposalId, testOutput)
        if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
          setDebugResult(result)
        }
      }
    } catch (requestError) {
      if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
        setValidationError(requestError instanceof Error ? requestError.message : 'Validation could not be generated.')
      }
    } finally {
      if (requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current) {
        setValidationAction(null)
      }
    }
  }

  async function runSandbox() {
    if (!repository || !selectedIssue || !codeProposal) return
    const [owner, name] = repository.full_name.split('/')
    const requestId = issueSelectionRequest.current
    const planRequestId = planRevisionRequest.current
    const current = () => requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current
    setSandboxRunning(true)
    setSandboxError(null)
    setSandboxRun(null)
    try {
      const { id } = await startSandboxRun(owner, name, selectedIssue.number, codeProposal.proposal_id)
      const deadline = Date.now() + 210000
      while (current() && Date.now() < deadline) {
        const result = await getSandboxRun(owner, name, selectedIssue.number, id)
        if (!current()) return
        setSandboxRun(result)
        if (result.status !== 'queued' && result.status !== 'running') return
        await new Promise((resolve) => window.setTimeout(resolve, 2000))
      }
      if (current()) setSandboxError('Sandbox result timed out. Check that the local worker is running.')
    } catch (requestError) {
      if (current()) setSandboxError(requestError instanceof Error ? requestError.message : 'Sandbox run failed.')
    } finally {
      if (current()) setSandboxRunning(false)
    }
  }

  async function authorizeSandbox() {
    setSandboxUnlocking(true)
    setSandboxError(null)
    try {
      await unlockSandbox(sandboxCode.trim())
      setSandboxUnlocked(true)
      setSandboxCode('')
    } catch (requestError) {
      setSandboxError(requestError instanceof Error ? requestError.message : 'Sandbox could not be unlocked.')
    } finally {
      setSandboxUnlocking(false)
    }
  }

  async function submitDraftPr() {
    if (!repository || !selectedIssue || !codeProposal) return
    const [owner, name] = repository.full_name.split('/')
    const requestId = issueSelectionRequest.current
    const planRequestId = planRevisionRequest.current
    const current = () => requestId === issueSelectionRequest.current && planRequestId === planRevisionRequest.current
    setIsCreatingPr(true)
    setDraftPrError(null)
    try {
      const attempt = await createDraftPr(owner, name, selectedIssue.number, codeProposal.proposal_id)
      if (current()) {
        setDraftPrAttempt(attempt)
        setDraftPrHistory((history) => [attempt, ...history.filter((item) => item.proposal_id !== attempt.proposal_id)])
        setDraftPrConfirming(false)
        setDraftPrConfirmation('')
      }
    } catch (requestError) {
      if (current()) {
        setDraftPrError(requestError instanceof Error ? requestError.message : 'Draft PR creation failed.')
        try {
          const attempt = await getDraftPr(owner, name, selectedIssue.number)
          if (current()) {
            setDraftPrAttempt(attempt)
            if (attempt) setDraftPrHistory((history) => [attempt, ...history.filter((item) => item.proposal_id !== attempt.proposal_id)])
          }
        } catch (statusError) {
          if (current()) {
            setDraftPrLoaded(false)
            setDraftPrError(statusError instanceof Error
              ? `PR status could not be checked: ${statusError.message}. Inspect GitHub before retrying.`
              : 'PR status could not be checked. Inspect GitHub before retrying.')
          }
        }
      }
    } finally {
      if (current()) setIsCreatingPr(false)
    }
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="/" aria-label="Forge home">
          <span className="brand-mark" aria-hidden="true">&lt;/&gt;</span>
          <span>forge<span className="brand-period">.</span></span>
        </a>
        <div className="topbar-right">
          <span className="phase-label">
            <span className="status-dot" />
            {codeProposal
              ? 'PHASE 03 · DRAFT VALIDATION'
              : selectedIssue ? 'PHASE 02 · ISSUE PLANNING' : 'PHASE 01 · REPOSITORIES'}
          </span>
          <button
            className="github-connect"
            type="button"
            disabled={!githubStatus?.configured || isConnecting || githubStatus.pending_install}
            onClick={() => void connectGitHub()}
            title={!githubStatus?.configured ? 'Configure a GitHub App to enable installation.' : undefined}
          >
            {isConnecting
              ? 'Connecting…'
              : githubStatus?.connected
                ? 'GitHub connected'
                : githubStatus?.pending_install
                  ? 'Installation pending'
                  : 'Connect GitHub'}
          </button>
          <a className="github-link" href="https://github.com" target="_blank" rel="noreferrer">
            GitHub <span aria-hidden="true">↗</span>
          </a>
        </div>
      </header>

      <main>
        <section className="intro">
          <div className="eyebrow"><span /> YOUR ENGINEERING WORKSPACE</div>
          <h1>Start with an issue.<br /><span>Ship with confidence.</span></h1>
          <p>Explore public repositories, or connect a GitHub App to browse the repositories you have granted it access to.</p>
        </section>

        <section className="repository-panel" aria-label="Repository lookup">
          <form className="repository-form" onSubmit={(event) => void loadRepository(event)}>
            <label htmlFor="repository">GITHUB REPOSITORY</label>
            <div className="input-row">
              <input
                id="repository"
                autoComplete="url"
                placeholder="github.com/owner/repository or owner/repository"
                value={repositoryInput}
                onChange={(event) => setRepositoryInput(event.target.value)}
                onFocus={(event) => {
                  if (!repositoryInput) event.currentTarget.setSelectionRange(0, 0)
                }}
                onClick={(event) => {
                  if (!repositoryInput) event.currentTarget.setSelectionRange(0, 0)
                }}
                onPaste={(event) => {
                  const pastedText = event.clipboardData.getData('text/plain').trim()
                  if (/^https?:\/\/github\.com\//i.test(pastedText)) {
                    event.preventDefault()
                    setRepositoryInput(pastedText)
                    setError(null)
                  }
                }}
                aria-describedby={error ? 'form-error' : 'repository-hint'}
              />
              <button type="submit" disabled={isLoading}>
                {isLoading ? 'Loading…' : 'Explore issues'} <span aria-hidden="true">→</span>
              </button>
            </div>
            <p id={error ? 'form-error' : 'repository-hint'} className={error ? 'form-note error' : 'form-note'} role={error ? 'alert' : undefined}>
              {error ?? 'Paste a GitHub URL or enter owner/repository. Try kenshoo/python-style-guide.'}
            </p>
            {githubStatus && !githubStatus.configured && (
              <p className="github-setup-note">Private repository access needs GitHub App configuration.</p>
            )}
            {githubMessage && <p className="github-message" role="status">{githubMessage}</p>}
            {githubStatus?.configured && githubStatus.pending_install && !githubStatus.connected && (
              <div className="installation-completion">
                <label htmlFor="installation-reference">ALREADY ON GITHUB INSTALLATION SETTINGS?</label>
                <div className="installation-completion-row">
                  <input
                    id="installation-reference"
                    placeholder="Paste installation URL or ID"
                    value={installationReference}
                    onChange={(event) => setInstallationReference(event.target.value)}
                  />
                  <button
                    type="button"
                    disabled={isCompletingInstall || !installationReference.trim()}
                    onClick={() => void completeExistingInstallation()}
                  >
                    {isCompletingInstall ? 'Connecting…' : 'Finish connection'}
                  </button>
                </div>
                <p>Copy the URL or ID from github.com/settings/installations/…</p>
              </div>
            )}
            {githubStatus?.connected && installedRepositories.length > 0 && (
              <label className="installed-repository-picker" htmlFor="installed-repository">
                <span>YOUR INSTALLED REPOSITORIES</span>
                <select
                  id="installed-repository"
                  value={selectedInstalledRepository}
                  onChange={(event) => {
                    if (event.target.value) void loadInstalledRepository(event.target.value)
                  }}
                  disabled={isLoading}
                >
                  <option value="">Choose an installed repository…</option>
                  {installedRepositories.map((installedRepository) => (
                    <option key={installedRepository.id} value={installedRepository.full_name}>
                      {installedRepository.full_name}{installedRepository.private ? ' · private' : ''}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </form>
        </section>

        {repository ? (
          <section className="results" aria-live="polite">
            <div className="repo-heading">
              <div>
                <div className="eyebrow">REPOSITORY</div>
                <h2>{repository.full_name}</h2>
                <p>{repository.description || 'No repository description provided.'}</p>
              </div>
              <a className="repo-link" href={repository.html_url} target="_blank" rel="noreferrer">
                View on GitHub <span aria-hidden="true">↗</span>
              </a>
            </div>

            <div className="issues-heading">
              <div>
                <h3>Issues <span className="count">{issues.length}</span></h3>
                <p>Select an issue to review its requirements and prepare a plan.</p>
              </div>
              <div className="state-tabs" aria-label="Issue state">
                {issueStates.map((issueState) => (
                  <button
                    className={state === issueState ? 'state-tab selected' : 'state-tab'}
                    key={issueState}
                    type="button"
                    aria-pressed={state === issueState}
                    disabled={isLoading}
                    onClick={() => void changeIssueState(issueState)}
                  >
                    {issueState[0].toUpperCase() + issueState.slice(1)}
                  </button>
                ))}
              </div>
            </div>

            {isLoading ? (
              <div className="empty-state">Loading issues…</div>
            ) : issues.length > 0 ? (
              <div className="issue-list">
                {issues.map((issue) => (
                  <IssueCard
                    issue={issue}
                    key={issue.number}
                    isSelected={selectedIssue?.number === issue.number}
                    onSelect={() => selectIssue(issue)}
                  />
                ))}
              </div>
            ) : (
              <div className="empty-state">No {state === 'all' ? '' : `${state} `}issues found for this repository.</div>
            )}

            {selectedIssue && planDraft && (
              <section className="issue-review" aria-labelledby="issue-review-heading">
                <div className="issue-review-heading">
                  <div>
                    <div className="eyebrow">ISSUE #{selectedIssue.number}</div>
                    <h3 id="issue-review-heading">{selectedIssue.title}</h3>
                  </div>
                  <a href={selectedIssue.html_url} target="_blank" rel="noreferrer">
                    Open on GitHub ↗
                  </a>
                </div>
                <div className="issue-description">
                  <h4>Original issue description</h4>
                  <p>{selectedIssue.body || 'This issue has no description.'}</p>
                </div>
                <div className="plan-editor">
                  <div className="plan-editor-heading">
                    <div>
                      <h4>Requirements &amp; implementation plan</h4>
                      <p>Generate an AI draft from this issue, then review and edit it before approving the plan.</p>
                    </div>
                    <div className="plan-tools">
                      <span className={`plan-status ${planDraft.status}`}>
                        {planDraft.status === 'reviewed' ? 'REVIEWED' : 'DRAFT'}
                      </span>
                      <button
                        type="button"
                        className="analyze-issue-button"
                        disabled={isAnalyzingIssue || isSavingPlan || isBusyWithProposal}
                        onClick={() => void analyzeSelectedIssue()}
                      >
                        {isAnalyzingIssue ? 'Analyzing…' : 'Analyze with AI'}
                      </button>
                    </div>
                  </div>
                  <p className="plan-provider-note">
                    {aiStatusError ?? aiStatus?.message ?? 'Checking AI settings…'} Clicking Analyze sends this issue’s title, description, and labels to the configured provider; repository code and GitHub credentials are not sent.
                  </p>
                  <label>
                    Issue summary
                    <input
                      value={planDraft.summary}
                      disabled={isAnalyzingIssue || isSavingPlan || isBusyWithProposal}
                      onChange={(event) => updatePlanField('summary', event.target.value)}
                    />
                  </label>
                  <label>
                    Requirements to address
                    <textarea
                      rows={5}
                      value={planDraft.requirements}
                      disabled={isAnalyzingIssue || isSavingPlan || isBusyWithProposal}
                      onChange={(event) => updatePlanField('requirements', event.target.value)}
                      placeholder="Edit or clarify the required behavior and scope."
                    />
                  </label>
                  <label>
                    Acceptance criteria
                    <textarea
                      rows={3}
                      value={planDraft.acceptanceCriteria}
                      disabled={isAnalyzingIssue || isSavingPlan || isBusyWithProposal}
                      onChange={(event) => updatePlanField('acceptanceCriteria', event.target.value)}
                      placeholder="Add observable outcomes that will confirm the issue is resolved."
                    />
                  </label>
                  <label>
                    Implementation plan
                    <textarea
                      rows={4}
                      value={planDraft.implementationPlan}
                      disabled={isAnalyzingIssue || isSavingPlan || isBusyWithProposal}
                      onChange={(event) => updatePlanField('implementationPlan', event.target.value)}
                    />
                  </label>
                  <label>
                    Risks
                    <textarea
                      rows={3}
                      value={planDraft.risks}
                      disabled={isAnalyzingIssue || isSavingPlan || isBusyWithProposal}
                      onChange={(event) => updatePlanField('risks', event.target.value)}
                      placeholder="Potential regressions, dependencies, or unknowns."
                    />
                  </label>
                  <label>
                    Assumptions
                    <textarea
                      rows={3}
                      value={planDraft.assumptions}
                      disabled={isAnalyzingIssue || isSavingPlan || isBusyWithProposal}
                      onChange={(event) => updatePlanField('assumptions', event.target.value)}
                      placeholder="Unverified assumptions that need confirmation."
                    />
                  </label>
                  <p className="plan-local-note">Plans are stored in the local workflow database. Saving a plan does not generate or execute code.</p>
                  {planError && <p className="plan-feedback error" role="alert">{planError}</p>}
                  {planMessage && <p className="plan-feedback" role="status">{planMessage}</p>}
                  <div className="plan-actions">
                    <button
                      type="button"
                      disabled={isSavingPlan || isAnalyzingIssue || isBusyWithProposal}
                      onClick={() => void savePlan('draft')}
                    >
                      {isSavingPlan ? 'Saving…' : 'Save draft'}
                    </button>
                    <button
                      type="button"
                      className="review-plan-button"
                      disabled={isSavingPlan || isAnalyzingIssue || isBusyWithProposal}
                      onClick={() => void savePlan('reviewed')}
                    >
                      Mark plan reviewed
                    </button>
                  </div>
                </div>
                <section className="code-generation-panel" aria-labelledby="code-generation-heading">
                  <div className="code-generation-heading">
                    <div>
                      <h4 id="code-generation-heading">Code proposal</h4>
                      <p>Generate a diff from selected repository files. Generation does not execute code or write to GitHub.</p>
                    </div>
                    {planDraft.status !== 'reviewed' && (
                      <span className="plan-local-note">Mark the plan reviewed first.</span>
                    )}
                  </div>
                  <p className="plan-provider-note">
                    Loading file names does not send source code. Generating a proposal sends the selected file contents and reviewed plan to the configured AI provider.
                    The complete generated contents of changed files are stored unencrypted in Forge&apos;s local database, including private code.
                    Avoid selecting files containing private or sensitive data.
                  </p>
                  {draftPrHistoryError && <p className="plan-feedback error" role="alert">Draft PR history: {draftPrHistoryError}</p>}
                  {draftPrHistory.filter((attempt) => attempt.proposal_id !== codeProposal?.proposal_id).length > 0 && (
                    <section className="validation-panel" aria-label="Previous draft PR attempts">
                      <h5>Previous draft PR attempts</h5>
                      <p>Inspect GitHub before creating another PR, especially if an earlier attempt was interrupted or uncertain.</p>
                      {draftPrHistory.filter((attempt) => attempt.proposal_id !== codeProposal?.proposal_id).map((attempt) => (
                        <div className="validation-result" key={attempt.proposal_id}>
                          <p>{attempt.status.replace('_', ' ')} · <code>{attempt.branch}</code></p>
                          <p>{attempt.message}</p>
                          {attempt.pull_request_url && <a href={attempt.pull_request_url} target="_blank" rel="noreferrer">Open draft PR on GitHub</a>}
                        </div>
                      ))}
                    </section>
                  )}
                  <section className="source-search" aria-label="Local semantic search">
                    <h5>Local semantic search</h5>
                    <p className="plan-provider-note">
                      Indexing downloads up to 25 eligible files from GitHub and stores their text and embeddings unencrypted in Forge&apos;s local database.
                      The first run downloads a local embedding model; repository contents are not sent to the model provider.
                      Common secret paths and recognizable credentials are excluded, but review sensitive repositories before indexing.
                    </p>
                    <div className="source-search-controls">
                      <button type="button" disabled={semanticAction !== null} onClick={() => void buildSemanticIndex()}>
                        {semanticAction === 'index' ? 'Indexing…' : semanticIndex ? 'Rebuild local index' : 'Index repository locally'}
                      </button>
                      {semanticIndex && (
                        <button type="button" disabled={semanticAction !== null} onClick={() => void removeSemanticIndex()}>
                          Delete local index
                        </button>
                      )}
                    </div>
                    {semanticIndex && (
                      <p className="plan-local-note">
                        Indexed {semanticIndex.files_indexed} files and {semanticIndex.chunks_indexed} chunks at commit {semanticIndex.commit_sha}.
                        {semanticIndex.files_skipped > 0 && ` Skipped ${semanticIndex.files_skipped} files.`}
                        {semanticIndex.truncated && ' This index is partial.'} Rebuild after the repository changes.
                      </p>
                    )}
                    {semanticMessage && <p className="plan-local-note" role="status">{semanticMessage}</p>}
                    {semanticError && <p className="plan-feedback error" role="alert">{semanticError}</p>}
                    <label htmlFor="semantic-search-query">Search by meaning</label>
                    <div className="source-search-controls">
                      <input
                        id="semantic-search-query"
                        value={semanticQuery}
                        maxLength={200}
                        disabled={!semanticIndex || semanticAction !== null}
                        onChange={(event) => {
                          setSemanticQuery(event.target.value)
                          setSemanticResults(null)
                        }}
                        placeholder="Describe the code you are looking for"
                      />
                      <button type="button" disabled={!semanticIndex || !semanticQuery.trim() || semanticAction !== null} onClick={() => void runSemanticSearch()}>
                        {semanticAction === 'search' ? 'Searching…' : 'Search by meaning'}
                      </button>
                    </div>
                    {semanticResults && (
                      <div className="source-search-results" aria-live="polite">
                        <p className="plan-local-note">Results are similarity-ranked suggestions from the indexed commit, not verified matches. Proposals use the current branch; reload the file list to select a result.</p>
                        {semanticResults.matches.map((match, index) => {
                          const selected = selectedSourceFiles.includes(match.path)
                          const available = sourceFiles.some((file) => file.path === match.path)
                          return (
                            <div className="source-search-match" key={`${match.path}-${match.line}-${index}`}>
                              <div>
                                <strong>{match.path}:{match.line} · similarity {match.score.toFixed(2)}</strong>
                                <pre>{match.excerpt}</pre>
                              </div>
                              <button
                                type="button"
                                disabled={selected || !available || isBusyWithProposal || selectedSourceFiles.length >= MAX_SELECTABLE_FILES}
                                onClick={() => setSelectedSourceFiles((current) =>
                                  current.includes(match.path) || current.length >= MAX_SELECTABLE_FILES
                                    ? current
                                    : [...current, match.path],
                                )}
                                aria-label={`Select semantic result ${match.path}`}
                              >
                                {selected ? 'Selected' : 'Select'}
                              </button>
                            </div>
                          )
                        })}
                      </div>
                    )}
                  </section>
                  <div className="source-file-actions">
                    <button
                      type="button"
                      disabled={isLoadingSourceFiles || isBusyWithProposal || isSearchingSource}
                      onClick={() => void loadSourceFiles()}
                    >
                      {isLoadingSourceFiles ? 'Loading files…' : sourceFiles.length ? 'Reload file list' : 'Load repository files'}
                    </button>
                    {sourceFiles.length > 0 && (
                      <span>{selectedSourceFiles.length} / {MAX_SELECTABLE_FILES} selected</span>
                    )}
                  </div>
                  {sourceFiles.length > 0 && (
                    <div className="source-search">
                      <label htmlFor="source-search-query">Search file contents</label>
                      <p className="plan-local-note">Keyword search reads up to 10 eligible files from GitHub per batch. No source is sent to the AI provider or saved as an index. Search all batches for complete results; large and sensitive files are excluded.</p>
                      <div className="source-search-controls">
                        <input
                          id="source-search-query"
                          value={sourceQuery}
                          maxLength={200}
                          disabled={isSearchingSource || isBusyWithProposal}
                          onChange={(event) => {
                            setSourceQuery(event.target.value)
                            setSourceSearchResult(null)
                            setSourceSearchError(null)
                          }}
                          placeholder="Search keywords, e.g. authentication"
                        />
                        <button
                          type="button"
                          disabled={!sourceQuery.trim() || isSearchingSource || isBusyWithProposal}
                          onClick={() => void searchSourceFiles(0)}
                        >
                          {isSearchingSource ? 'Searching…' : 'Search files'}
                        </button>
                      </div>
                      {sourceSearchError && <p className="plan-feedback error" role="alert">{sourceSearchError}</p>}
                      {sourceSearchResult && (
                        <div className="source-search-results" aria-live="polite">
                          <p className="plan-local-note">
                            {sourceSearchResult.searched + sourceSearchResult.skipped > 0
                              ? `Batch ${sourceSearchOffset + 1}–${sourceSearchOffset + sourceSearchResult.searched + sourceSearchResult.skipped} of ${sourceSearchResult.total} eligible files; ${sourceSearchResult.searched} searched, ${sourceSearchResult.skipped} skipped.`
                              : 'No files in this batch. The repository may have changed.'}
                            {sourceSearchResult.truncated && ' The repository list is truncated; not all files are searchable.'}
                          </p>
                          {sourceSearchResult.matches.length === 0 && <p className="plan-local-note">No matches in this batch.</p>}
                          {sourceSearchResult.matches.map((match) => {
                            const selected = selectedSourceFiles.includes(match.path)
                            const available = sourceFiles.some((file) => file.path === match.path)
                            return (
                              <div className="source-search-match" key={match.path}>
                                <div>
                                  <strong>{match.path}{match.line !== null ? `:${match.line}` : ''}</strong>
                                  {match.excerpt !== null && <pre>{match.excerpt}</pre>}
                                  {!available && <p className="plan-local-note">File list changed; reload it to select this file.</p>}
                                </div>
                                <button
                                  type="button"
                                  disabled={selected || !available || isBusyWithProposal || selectedSourceFiles.length >= MAX_SELECTABLE_FILES}
                                  onClick={() => setSelectedSourceFiles((current) =>
                                    current.includes(match.path) || current.length >= MAX_SELECTABLE_FILES
                                      ? current
                                      : [...current, match.path],
                                  )}
                                  aria-label={`Select ${match.path}`}
                                >
                                  {selected ? 'Selected' : 'Select'}
                                </button>
                              </div>
                            )
                          })}
                          <div className="source-search-controls">
                            <button type="button" disabled={sourceSearchOffset === 0 || isSearchingSource || isBusyWithProposal} onClick={() => void searchSourceFiles(Math.max(0, sourceSearchOffset - 10))}>Previous batch</button>
                            <button type="button" disabled={sourceSearchResult.next_offset === null || isSearchingSource || isBusyWithProposal} onClick={() => {
                              if (sourceSearchResult.next_offset !== null) void searchSourceFiles(sourceSearchResult.next_offset)
                            }}>Next batch</button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                  {sourceFiles.length > 0 && (
                    <label className="source-file-picker">
                      SOURCE FILES (UP TO {MAX_SELECTABLE_FILES})
                      <select
                        multiple
                        size={8}
                        value={selectedSourceFiles}
                        disabled={isBusyWithProposal}
                        onChange={(event) => {
                          const paths = Array.from(
                            event.currentTarget.selectedOptions,
                            (option) => option.value,
                          )
                          if (paths.length > MAX_SELECTABLE_FILES) {
                            setSourceFilesError(`Choose no more than ${MAX_SELECTABLE_FILES} files.`)
                            return
                          }
                          setSelectedSourceFiles(paths)
                          setSourceFilesError(null)
                        }}
                      >
                        {sourceFiles.map((file) => (
                          <option key={file.path} value={file.path}>
                            {file.path} · {Math.ceil(file.size / 1024)} KB
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  {sourceFilesLoaded && sourceFiles.length === 0 && (
                    <p className="plan-local-note">No eligible text source files were found in this repository. Large, binary, and sensitive files are excluded.</p>
                  )}
                  {sourceFilesTruncated && (
                    <p className="plan-local-note">The repository file list is large; only the first matching files are shown.</p>
                  )}
                  {sourceFilesError && <p className="plan-feedback error" role="alert">{sourceFilesError}</p>}
                  {proposalError && <p className="plan-feedback error" role="alert">{proposalError}</p>}
                  <label>
                    New file paths (optional, one per line)
                    <textarea
                      rows={2}
                      value={newSourcePaths}
                      disabled={isBusyWithProposal}
                      onChange={(event) => setNewSourcePaths(event.target.value)}
                      placeholder="test_string_utils.py"
                    />
                  </label>
                  <p className="plan-local-note">Select at least one existing file for context. Up to five existing and new paths total; new paths must not exist at the proposal base.</p>
                  <button
                    type="button"
                    className="generate-proposal-button"
                    disabled={
                      planDraft.status !== 'reviewed' ||
                      selectedSourceFiles.length === 0 ||
                      selectedSourceFiles.length + newSourcePaths.split('\n').filter((path) => path.trim()).length > MAX_SELECTABLE_FILES ||
                      isBusyWithProposal ||
                      isAnalyzingIssue ||
                      isSavingPlan
                    }
                    onClick={() => void createCodeProposal()}
                  >
                    {isGeneratingProposal ? 'Generating proposal…' : 'Generate code proposal'}
                  </button>
                  {codeProposal && (
                    <div className="proposal-result" aria-live="polite">
                      <div>
                        <h5>Saved draft diff</h5>
                        <p>{codeProposal.file_paths.join(', ')} · not applied to the default branch</p>
                        <p>{codeProposal.base_commit_sha ? `Proposal base commit: ${codeProposal.base_commit_sha}` : 'This older proposal does not record its original base commit.'}</p>
                      </div>
                      <pre>{codeProposal.diff}</pre>
                      <section className="validation-panel" aria-label="Local sandbox tests">
                        <h5>Local sandbox tests · Python pytest</h5>
                        <p className="plan-provider-note">
                          Runs the repository&apos;s existing pytest tests with this diff on a downloaded GitHub commit.
                          Generated test drafts are not included. No dependencies are installed and no source is sent to the AI provider.
                          The container has no network or credentials, but Docker is not a strong boundary for hostile code.
                          Only run repositories you trust.
                        </p>
                        <p>Worker: {sandboxOnline === null ? 'checking' : sandboxOnline ? 'online' : 'offline'}.
                          {sandboxOnline === false && ' See the README for setup.'}
                        </p>
                        {sandboxStatusError && <p className="plan-feedback error" role="alert">{sandboxStatusError}</p>}
                        {!sandboxUnlocked && (
                          <div className="debug-panel">
                            <label htmlFor="sandbox-code">Unlock local sandbox and draft PR actions in this browser</label>
                            <p>In a terminal, run <code>python3 sandbox/worker.py authorize</code> and paste the local code below. Keep it private.</p>
                            <input
                              id="sandbox-code"
                              type="password"
                              autoComplete="off"
                              value={sandboxCode}
                              onChange={(event) => setSandboxCode(event.target.value)}
                            />
                            <button type="button" disabled={!sandboxCode.trim() || sandboxUnlocking} onClick={() => void authorizeSandbox()}>
                              {sandboxUnlocking ? 'Unlocking…' : 'Unlock local actions'}
                            </button>
                          </div>
                        )}
                        <div className="validation-actions">
                          <button
                            type="button"
                            disabled={!sandboxOnline || !sandboxUnlocked || planDraft.status !== 'reviewed' || isBusyWithProposal || isAnalyzingIssue || isSavingPlan}
                            onClick={() => void runSandbox()}
                          >
                            {sandboxRunning ? 'Running sandbox tests…' : 'Run pytest in local sandbox'}
                          </button>
                        </div>
                        {sandboxError && <p className="plan-feedback error" role="alert">{sandboxError}</p>}
                        {sandboxRun && (
                          <div className="validation-result">
                            <h5>Sandbox result: {sandboxRun.status === 'passed' ? 'pytest exited successfully' : sandboxRun.status.replace('_', ' ')}</h5>
                            {sandboxRun.stale && <p>This result is stale because the plan or proposal changed.</p>}
                            {sandboxRun.commit_sha && <p>Tested snapshot commit: {sandboxRun.commit_sha}. {sandboxRun.proposal_base_verified ? 'This is the proposal’s recorded base.' : 'The proposal’s original base commit is not recorded.'}</p>}
                            {sandboxRun.output && <pre>{sandboxRun.output}</pre>}
                          </div>
                        )}
                      </section>
                      <section className="validation-panel" aria-label="Draft pull request">
                        <h5>Draft pull request</h5>
                        <p className="plan-provider-note">
                          A confirmed action creates a branch and draft PR on GitHub, and may trigger GitHub Actions.
                          Disable Actions in the dedicated test repository until reviewed. Forge never merges; a human must review and merge.
                        </p>
                        {draftPrSettingsError && <p className="plan-feedback error" role="alert">{draftPrSettingsError}</p>}
                        {draftPrSettings && !draftPrSettings.enabled && (
                          <p>Draft PRs are disabled. Configure one dedicated test repository and the required GitHub App permissions; see the README.</p>
                        )}
                        {draftPrSettings?.enabled && draftPrSettings.allowed_repository?.toLowerCase() !== repository?.full_name.toLowerCase() && (
                          <p>Draft PRs are restricted to the configured test repository: {draftPrSettings.allowed_repository}.</p>
                        )}
                        {!codeProposal.has_pr_content && <p>Regenerate this older proposal to prepare a draft PR.</p>}
                        {draftPrError && <p className="plan-feedback error" role="alert">{draftPrError}</p>}
                        {draftPrAttempt && (
                          <div className="validation-result">
                            <h5>Attempt: {draftPrAttempt.status.replace('_', ' ')}</h5>
                            <p>{draftPrAttempt.message}</p>
                            <p>Branch: <code>{draftPrAttempt.branch}</code></p>
                            {draftPrAttempt.pull_request_url && (
                              <p><a href={draftPrAttempt.pull_request_url} target="_blank" rel="noreferrer">Open draft PR on GitHub</a></p>
                            )}
                          </div>
                        )}
                        {!draftPrAttempt && !draftPrConfirming && (
                          <button
                            type="button"
                            disabled={
                              !draftPrSettings?.enabled ||
                              draftPrSettings.allowed_repository?.toLowerCase() !== repository?.full_name.toLowerCase() ||
                              !codeProposal.has_pr_content || !draftPrLoaded || !draftPrHistoryLoaded || !sandboxUnlocked ||
                              planDraft.status !== 'reviewed' || isBusyWithProposal || isAnalyzingIssue || isSavingPlan
                            }
                            onClick={() => setDraftPrConfirming(true)}
                          >
                            Prepare draft PR
                          </button>
                        )}
                        {draftPrConfirming && !draftPrAttempt && (
                          <div className="debug-panel">
                            <p>Review the saved diff before creating a draft PR for issue #{selectedIssue?.number} in {repository?.full_name}.</p>
                            <label htmlFor="draft-pr-confirmation">Type the repository name to confirm</label>
                            <input
                              id="draft-pr-confirmation"
                              value={draftPrConfirmation}
                              disabled={isCreatingPr}
                              onChange={(event) => setDraftPrConfirmation(event.target.value)}
                            />
                            <div className="validation-actions">
                              <button
                                type="button"
                                disabled={isBusyWithProposal || !draftPrLoaded || !sandboxUnlocked || draftPrConfirmation.trim().toLowerCase() !== repository?.full_name.toLowerCase()}
                                onClick={() => void submitDraftPr()}
                              >
                                {isCreatingPr ? 'Creating draft PR…' : 'Confirm create draft PR'}
                              </button>
                              <button type="button" disabled={isCreatingPr} onClick={() => setDraftPrConfirming(false)}>Cancel</button>
                            </div>
                          </div>
                        )}
                      </section>
                      <section className="validation-panel" aria-label="Draft validation">
                        <h5>Draft validation</h5>
                        <p className="plan-provider-note">
                          Each action sends the reviewed plan and saved diff to the configured AI provider. Results are saved locally for this proposal. No code or tests are run or applied; AI results can be wrong and require human review.
                        </p>
                        <div className="validation-actions">
                          <button
                            type="button"
                            disabled={planDraft.status !== 'reviewed' || isBusyWithProposal || isAnalyzingIssue || isSavingPlan}
                            onClick={() => void runValidation('tests')}
                          >
                            {validationAction === 'tests' ? 'Generating tests…' : 'Generate draft tests'}
                          </button>
                          <button
                            type="button"
                            disabled={planDraft.status !== 'reviewed' || isBusyWithProposal || isAnalyzingIssue || isSavingPlan}
                            onClick={() => void runValidation('review')}
                          >
                            {validationAction === 'review' ? 'Reviewing…' : 'Review draft diff'}
                          </button>
                        </div>
                        {validationError && <p className="plan-feedback error" role="alert">{validationError}</p>}
                        {validationArtifacts?.tests && (
                          <div className="validation-result">
                            <h5>Generated test drafts · not run</h5>
                            <p>{validationArtifacts.tests.content.summary}</p>
                            {validationArtifacts.tests.content.test_cases.length === 0 && <p>No test code was generated with the available context.</p>}
                            {validationArtifacts.tests.content.test_cases.map((test, index) => (
                              <article key={`${index}-${test.name}`}>
                                <strong>{test.name}</strong>
                                <p>{test.purpose}{test.suggested_path ? ` · Suggested: ${test.suggested_path}` : ''}</p>
                                <pre>{test.code}</pre>
                              </article>
                            ))}
                            {validationArtifacts.tests.content.limitations.map((limitation, index) => <p key={index}>Limitation: {limitation}</p>)}
                          </div>
                        )}
                        {validationArtifacts?.review && (
                          <div className="validation-result">
                            <h5>AI review · not a test result</h5>
                            <p>{validationArtifacts.review.content.summary}</p>
                            {validationArtifacts.review.content.findings.length === 0 && <p>No findings were reported. This does not establish that the change is safe.</p>}
                            {validationArtifacts.review.content.findings.map((finding, index) => (
                              <article key={`${index}-${finding.title}`}>
                                <strong>{finding.severity.toUpperCase()} · {finding.title}</strong>
                                <p>Evidence: {finding.evidence}</p>
                                <p>Recommendation: {finding.recommendation}</p>
                              </article>
                            ))}
                            {validationArtifacts.review.content.limitations.map((limitation, index) => <p key={index}>Limitation: {limitation}</p>)}
                          </div>
                        )}
                        <div className="debug-panel">
                          <label htmlFor="test-output">Investigate test output</label>
                          <p>Paste sanitized output from a test you ran yourself. Clicking Investigate sends it, the plan, and the diff to the AI provider. Forge does not save the pasted output or debugging result; remove private information and credentials first.</p>
                          <textarea
                            id="test-output"
                            rows={5}
                            maxLength={12000}
                            value={testOutput}
                            disabled={isBusyWithProposal}
                            onChange={(event) => {
                              setTestOutput(event.target.value)
                              setDebugResult(null)
                            }}
                            placeholder="Paste a test failure or error message"
                          />
                          <button
                            type="button"
                            disabled={!testOutput.trim() || planDraft.status !== 'reviewed' || isBusyWithProposal || isAnalyzingIssue || isSavingPlan}
                            onClick={() => void runValidation('debug')}
                          >
                            {validationAction === 'debug' ? 'Investigating…' : 'Investigate test output'}
                          </button>
                          {debugResult && (
                            <div className="validation-result">
                              <h5>Debugging hypotheses · not reproduced</h5>
                              <p>{debugResult.content.summary}</p>
                              {debugResult.content.hypotheses.length === 0 && <p>No hypotheses were provided with the available information.</p>}
                              {debugResult.content.hypotheses.map((hypothesis, index) => (
                                <article key={`${index}-${hypothesis.title}`}>
                                  <strong>{hypothesis.title}</strong>
                                  <p>Evidence: {hypothesis.evidence}</p>
                                  <p>Suggested check: {hypothesis.next_step}</p>
                                </article>
                              ))}
                              {debugResult.content.limitations.map((limitation, index) => <p key={index}>Limitation: {limitation}</p>)}
                            </div>
                          )}
                        </div>
                      </section>
                    </div>
                  )}
                </section>
              </section>
            )}
          </section>
        ) : (
          <section className="how-it-works" aria-label="Workflow preview">
            <div className="section-caption">THE WORKFLOW, BUILT IN LAYERS</div>
            <div className="workflow-steps">
              <WorkflowStep number="01" title="Understand" text="Browse issues and repository context." active />
              <WorkflowStep number="02" title="Plan" text="Turn requirements into a reviewable plan." />
              <WorkflowStep number="03" title="Implement" text="Propose a focused, inspectable diff." />
              <WorkflowStep number="04" title="Validate" text="Run tests before a human-reviewed PR." />
            </div>
            <div className="safety-note">
              <span className="shield-icon" aria-hidden="true">◇</span>
              <span><strong>Human control stays in the loop.</strong> Generated changes will be reviewed before they become a pull request. Merging remains a human decision.</span>
            </div>
          </section>
        )}
      </main>

      <footer>
        <span>FORGE <span className="footer-divider">/</span> AUTONOMOUS SOFTWARE ENGINEER</span>
        <span>BUILT FOR REVIEWABLE CHANGE</span>
      </footer>
    </div>
  )
}

function IssueCard({
  issue,
  isSelected,
  onSelect,
}: {
  issue: Issue
  isSelected: boolean
  onSelect: () => void
}) {
  return (
    <article className={isSelected ? 'issue-card selected' : 'issue-card'}>
      <span className={`issue-state ${issue.state}`} aria-label={issue.state}>
        <span aria-hidden="true">{issue.state === 'open' ? '●' : '✓'}</span>
      </span>
      <div className="issue-content">
        <button className="issue-title" type="button" onClick={onSelect} aria-pressed={isSelected}>
          {issue.title}
        </button>
        <div className="issue-meta">
          <span>#{issue.number}</span>
          <span>opened by {issue.user.login}</span>
          <span>{new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(new Date(issue.created_at))}</span>
          <a href={issue.html_url} target="_blank" rel="noreferrer">GitHub ↗</a>
        </div>
        {issue.labels.length > 0 && (
          <div className="issue-labels">
            {issue.labels.map((label) => (
              <span className="issue-label" key={label.name} style={{ '--label-color': `#${label.color}` } as CSSProperties}>
                {label.name}
              </span>
            ))}
          </div>
        )}
      </div>
      <span className="issue-arrow" aria-hidden="true">↗</span>
    </article>
  )
}

function WorkflowStep({
  number,
  title,
  text,
  active = false,
}: {
  number: string
  title: string
  text: string
  active?: boolean
}) {
  return (
    <div className={active ? 'workflow-step active' : 'workflow-step'}>
      <span className="step-number">{number}</span>
      <h3>{title}</h3>
      <p>{text}</p>
    </div>
  )
}

export default App
