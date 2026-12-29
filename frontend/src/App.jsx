import { useState, useEffect, useRef, lazy, Suspense } from 'react'
import { FileText, ShieldAlert } from 'lucide-react'
import { LiveGazeDetector } from './utils/liveGazeDetector'
import { InterviewFSM, INTERVIEW_STATES, saveSessionState, loadSessionState, clearSessionState } from './utils/interviewFSM'
import {
  authFetch,
  broadcastAuthEvent,
  readCookie,
  refreshAccessToken,
  resolveRouteAccess,
  setAccessToken,
  setTokenStorageMode,
  subscribeAuthEvents,
} from './utils/authClient'
import { uploadRecordingChunked } from './utils/chunkedUpload'
import { classifyAnalysisStatus, nextPollDelayMs, POLL_MAX_CONSECUTIVE_ERRORS } from './utils/processingState'
import { answerPosition } from './utils/interviewFSM'
import { extractApiErrorMessage } from './utils/apiError'
import { Navbar } from './components/Navbar'
import { BrowserSupportBanner } from './components/BrowserSupportBanner'
import { ErrorBoundary } from './components/ErrorBoundary'
import { RoleSelectStep } from './components/RoleSelectStep'
import { ScreeningStep } from './components/ScreeningStep'
import { SystemCheckStep } from './components/SystemCheckStep'
import { CalibrationStep } from './components/CalibrationStep'
import { ProcessingStep } from './components/ProcessingStep'
import { CandidateAuthPage, AdminLoginPage } from './components/AuthPages'

// Route-level code splitting so every JS bundle stays comfortably under 500 kB
const InterviewRoom = lazy(() => import('./components/InterviewRoom').then((m) => ({ default: m.InterviewRoom })))
const ReportView = lazy(() => import('./components/ReportView').then((m) => ({ default: m.ReportView })))
const CandidateDashboard = lazy(() => import('./components/CandidateDashboard').then((m) => ({ default: m.CandidateDashboard })))
const SettingsModal = lazy(() => import('./components/SettingsModal').then((m) => ({ default: m.SettingsModal })))
const CandidateProfilePage = lazy(() => import('./components/CandidateProfilePage').then((m) => ({ default: m.CandidateProfilePage })))
const ResumeLibraryPage = lazy(() => import('./components/ResumeLibraryPage').then((m) => ({ default: m.ResumeLibraryPage })))
const RecommendationsPage = lazy(() => import('./components/RecommendationsPage').then((m) => ({ default: m.RecommendationsPage })))
const LearningRoadmapPage = lazy(() => import('./components/LearningRoadmapPage').then((m) => ({ default: m.LearningRoadmapPage })))
const AdminConsolePage = lazy(() => import('./components/AdminConsolePage').then((m) => ({ default: m.AdminConsolePage })))
const RoomJoinPage = lazy(() => import('./components/RoomJoinPage').then((m) => ({ default: m.RoomJoinPage })))
const WaitingRoom = lazy(() => import('./components/WaitingRoom').then((m) => ({ default: m.WaitingRoom })))
const LiveInterviewRoom = lazy(() => import('./components/LiveInterviewRoom').then((m) => ({ default: m.LiveInterviewRoom })))
const RecordFixturePage = lazy(() => import('./RecordFixturePage'))

function RouteFallback() {
  return (
    <div className="py-16 text-center font-black uppercase text-xs text-slate-600">
      Loading view...
    </div>
  )
}

const STEPS = [
  { id: 'select', label: '1. Role & Resume' },
  { id: 'screening', label: '2. Screening Fit' },
  { id: 'precheck', label: '3. Pre-Flight' },
  { id: 'calibration', label: '4. Calibration' },
  { id: 'interview', label: '5. Interview' },
  { id: 'processing', label: '6. Pipeline' },
  { id: 'report', label: '7. Report' },
]

export default function App() {
  // Check developer fixture recording route first without conditional hooks
  if (typeof window !== 'undefined' && window.location.pathname.startsWith('/dev/record-fixture')) {
    return (
      <Suspense fallback={<RouteFallback />}>
        <RecordFixturePage />
      </Suspense>
    )
  }
  return <MainApp />
}

function MainApp() {
  // Auth & Routing State
  const [authReady, setAuthReady] = useState(false)
  const [authEnabled, setAuthEnabled] = useState(false)
  const [demoCredentialsEnabled, setDemoCredentialsEnabled] = useState(false)
  const [currentUser, setCurrentUser] = useState(null)
  const [pathname, setPathname] = useState(() =>
    typeof window !== 'undefined' ? window.location.pathname : '/',
  )

  const navigate = (to) => {
    const clean = (to || '/').split('?')[0].split('#')[0] || '/'
    if (typeof window !== 'undefined' && (window.location.pathname + window.location.search) !== to) {
      window.history.pushState({}, '', to)
    }
    setPathname(clean)
  }

  useEffect(() => {
    if (typeof window === 'undefined') return undefined
    const onPop = () => setPathname(window.location.pathname)
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

  // Application State
  const [currentStep, setCurrentStep] = useState('select')
  const [jobs, setJobs] = useState([])
  const [selectedJob, setSelectedJob] = useState(null)
  const [candidateName, setCandidateName] = useState('')
  const [resumeFile, setResumeFile] = useState(null)
  const [screeningResult, setScreeningResult] = useState(null)
  const [sessionId, setSessionId] = useState(null)
  const [consentChecked, setConsentChecked] = useState(false)
  const [activePreset, setActivePreset] = useState('strict')
  const [calibrationData, setCalibrationData] = useState(null)
  const [questions, setQuestions] = useState([])
  const [currentQuestionIndex, setCurrentQuestionIndex] = useState(0)
  const [processingStatus, setProcessingStatus] = useState({ stage: 'Starting...', video_pct: 0, audio_pct: 0 })
  const [reportData, setReportData] = useState(null)
  const [loadingScreening, setLoadingScreening] = useState(false)
  const [screeningError, setScreeningError] = useState('')
  const [bannerError, setBannerError] = useState('')
  const [onboardingStatus, setOnboardingStatus] = useState({
    checked: false,
    complete: true,
    profileCompleted: false,
    hasActiveResume: false,
    activeResume: null,
  })

  // Reset session to start over
  const handleResetSession = () => {
    clearSessionState()
    setSessionId(null)
    setResumeFile(null)
    setScreeningResult(null)
    setReportData(null)
    setQuestions([])
    setCurrentQuestionIndex(0)
    setCurrentStep('select')
    navigate('/')
  }

  // Modals
  const [isSettingsOpen, setIsSettingsOpen] = useState(false)
  const [isDashboardOpen, setIsDashboardOpen] = useState(false)

  // Media & Detector Refs
  const [mediaStream, setMediaStream] = useState(null)
  const mediaRecorderRef = useRef(null)
  const recordedChunksRef = useRef([])
  const liveGazeDetectorRef = useRef(new LiveGazeDetector('strict'))
  const fsmRef = useRef(new InterviewFSM(INTERVIEW_STATES.IDLE))

  // 0. Bootstrap auth flags and restore refresh session cleanly on boot
  useEffect(() => {
    let active = true
    const isHostedOrigin =
      typeof window !== 'undefined' &&
      Boolean(window.location?.hostname) &&
      !['localhost', '127.0.0.1', '::1'].includes(window.location.hostname)

    async function initAuth() {
      let enabled = isHostedOrigin
      let demoEnabled = false
      let tokenStorage = 'memory'
      const maxAttempts = isHostedOrigin ? 4 : 1
      for (let attempt = 0; attempt < maxAttempts; attempt++) {
        try {
          const cfgRes = await fetch('/api/auth/config')
          if (cfgRes.ok) {
            const cfg = await cfgRes.json()
            enabled = Boolean(cfg.auth_enabled)
            demoEnabled = Boolean(cfg.demo_credentials_enabled)
            tokenStorage = cfg.auth_token_storage === 'local' ? 'local' : 'memory'
            break
          }
        } catch {
          // Retry briefly on hosted cold starts; fail closed to auth enabled on hosted origins
        }
        if (attempt + 1 < maxAttempts) {
          await new Promise((resolve) => setTimeout(resolve, 1200 * (attempt + 1)))
        }
      }
      setTokenStorageMode(tokenStorage)
      if (active) {
        setAuthEnabled(enabled)
        setDemoCredentialsEnabled(demoEnabled)
      }

      let restoredUser = null
      if (readCookie('pluto_csrf_token')) {
        try {
          const refreshed = await refreshAccessToken()
          if (refreshed?.user) {
            restoredUser = refreshed.user
          }
        } catch {}
      }

      if (!restoredUser && !enabled && typeof window !== 'undefined' && window.localStorage) {
        const savedUser = window.localStorage.getItem('pluto_user')
        if (savedUser) {
          try {
            const parsed = JSON.parse(savedUser)
            if (parsed && parsed.id) {
              restoredUser = parsed
            }
          } catch {}
        }
      }

      if (!restoredUser && enabled && typeof window !== 'undefined' && window.localStorage) {
        try { window.localStorage.removeItem('pluto_user') } catch {}
      }

      if (active && restoredUser) {
        setCurrentUser(restoredUser)
        setCandidateName((prev) => prev || restoredUser.full_name || '')
        try { localStorage.setItem('pluto_user', JSON.stringify(restoredUser)) } catch {}
      }
      if (active) setAuthReady(true)
    }
    initAuth()
    return () => {
      active = false
    }
  }, [])

  const routeGuard = authReady
    ? resolveRouteAccess({ pathname, authEnabled, user: currentUser })
    : { allowed: true, redirectTo: null, view: 'loading' }

  const isCandidateOnboardingLocked = Boolean(
    authReady &&
      currentUser &&
      currentUser.role === 'candidate' &&
      onboardingStatus.checked &&
      !onboardingStatus.complete
  )

  const CANDIDATE_LOCKED_VIEWS = ['practice', 'recommendations', 'resumes', 'roadmap', 'rooms-join']

  useEffect(() => {
    if (!authReady || !currentUser || currentUser.role !== 'candidate') {
      setOnboardingStatus({
        checked: true,
        complete: true,
        profileCompleted: true,
        hasActiveResume: false,
        activeResume: null,
      })
      return undefined
    }
    let active = true
    setOnboardingStatus((prev) => ({ ...prev, checked: false }))
    authFetch('/api/candidate/profile')
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!active) return
        if (!data) {
          setOnboardingStatus({
            checked: true,
            complete: false,
            profileCompleted: false,
            hasActiveResume: false,
            activeResume: null,
          })
          return
        }
        const profDone = Boolean(data.profile?.profile_completed)
        const hasRes = Boolean(data.has_active_resume ?? data.active_resume)
        const complete = Boolean(data.onboarding_complete ?? (profDone && hasRes))
        setOnboardingStatus({
          checked: true,
          complete,
          profileCompleted: profDone,
          hasActiveResume: hasRes,
          activeResume: data.active_resume || null,
        })
      })
      .catch(() => {
        if (active) {
          setOnboardingStatus({
            checked: true,
            complete: true,
            profileCompleted: false,
            hasActiveResume: false,
            activeResume: null,
          })
        }
      })
    return () => { active = false }
  }, [authReady, currentUser?.id, currentUser?.role])

  useEffect(() => {
    if (authReady && routeGuard.redirectTo && routeGuard.redirectTo !== pathname) {
      navigate(routeGuard.redirectTo)
      return
    }
    if (
      isCandidateOnboardingLocked &&
      CANDIDATE_LOCKED_VIEWS.includes(routeGuard.view) &&
      pathname !== '/profile'
    ) {
      navigate('/profile?onboarding=1')
    }
  }, [authReady, routeGuard.redirectTo, routeGuard.view, pathname, isCandidateOnboardingLocked])

  // Multi-tab auth sync (BroadcastChannel + localStorage event fallback) and session-expired handling
  useEffect(() => {
    return subscribeAuthEvents((ev) => {
      if (ev.type === 'LOGOUT') {
        setAccessToken(null)
        setCurrentUser(null)
        if (typeof window !== 'undefined' && window.localStorage) {
          try { window.localStorage.removeItem('pluto_user') } catch {}
        }
        setBannerError('You were signed out in another tab.')
        if (authEnabled) navigate('/login')
      } else if (ev.type === 'SESSION_EXPIRED') {
        setAccessToken(null)
        setCurrentUser(null)
        if (typeof window !== 'undefined' && window.localStorage) {
          try { window.localStorage.removeItem('pluto_user') } catch {}
        }
        setBannerError('Your session expired. Please sign in again to continue.')
        if (authEnabled) navigate('/login?reason=expired')
      } else if (ev.type === 'LOGIN' && ev.user) {
        setCurrentUser(ev.user)
        setCandidateName((prev) => prev || ev.user.full_name || '')
        if (typeof window !== 'undefined' && window.localStorage) {
          try { window.localStorage.setItem('pluto_user', JSON.stringify(ev.user)) } catch {}
        }
        // Silently acquire an in-memory access token via the shared HttpOnly refresh cookie
        refreshAccessToken().catch(() => {})
      } else if (ev.type === 'REFRESH_COMPLETE' && ev.user) {
        setCurrentUser((prev) => prev || ev.user)
      }
    })
  }, [authEnabled])

  const handleLogout = async () => {
    const csrf = readCookie('pluto_csrf_token')
    try {
      await authFetch('/api/auth/logout', {
        method: 'POST',
        headers: csrf ? { 'X-CSRF-Token': csrf } : {},
      })
    } catch {
      // ignore network failures on logout cleanup
    }
    setAccessToken(null)
    setCurrentUser(null)
    setOnboardingStatus({
      checked: false,
      complete: true,
      profileCompleted: false,
      hasActiveResume: false,
      activeResume: null,
    })
    if (typeof window !== 'undefined' && window.localStorage) {
      try {
        window.localStorage.removeItem('pluto_user')
        window.localStorage.removeItem('pluto_access_token')
      } catch {}
    }
    broadcastAuthEvent({ type: 'LOGOUT' })
    handleResetSession()
    navigate(authEnabled ? '/login' : '/')
  }

  // 1. Fetch available jobs on mount
  useEffect(() => {
    async function fetchJobs() {
      const isLocal =
        typeof window === 'undefined' ||
        ['localhost', '127.0.0.1', '::1', ''].includes(window.location?.hostname || '')
      const endpoints = isLocal ? ['/api/jobs', '/api/jobs/', 'http://127.0.0.1:8000/api/jobs'] : ['/api/jobs']
      for (const ep of endpoints) {
        try {
          const res = await fetch(ep)
          if (res.ok) {
            const data = await res.json()
            if (Array.isArray(data) && data.length > 0) {
              setJobs(data)
              if (!selectedJob) {
                setSelectedJob(data[0])
              }
              break
            }
          }
        } catch (e) {
          // Fall through to next endpoint or default
        }
      }
    }
    fetchJobs()

    // Try session restore on mount (preserves interview, screening, processing & report on reload)
    const saved = loadSessionState()
    if (saved && saved.sessionId && saved.currentStep) {
      setSessionId(saved.sessionId)
      if (saved.candidateName) setCandidateName(saved.candidateName)
      if (saved.selectedJob) setSelectedJob(saved.selectedJob)
      if (saved.screeningResult) setScreeningResult(saved.screeningResult)
      if (saved.questions) setQuestions(saved.questions)
      if (saved.currentQuestionIndex !== undefined) setCurrentQuestionIndex(saved.currentQuestionIndex)
      if (['report', 'interview', 'screening', 'processing'].includes(saved.currentStep)) {
        setCurrentStep(saved.currentStep)
      }
    }
  }, [])

  // Resume status polling if restored directly onto the processing step after page reload (FE-8)
  useEffect(() => {
    if (authReady && currentStep === 'processing' && sessionId && !pollTimerRef.current) {
      pollAnalysisStatus(0, 0)
    }
  }, [authReady, currentStep, sessionId])

  // Auto-fetch report data if entering or restored on report step without reportData
  useEffect(() => {
    if (authReady && currentStep === 'report' && !reportData && sessionId) {
      authFetch(`/api/report/${sessionId}`)
        .then((res) => (res.ok ? res.json() : null))
        .then((data) => {
          if (data) {
            setReportData(data)
          }
        })
        .catch((err) => console.warn('Auto-reload report error:', err))
    }
  }, [authReady, currentStep, reportData, sessionId])

  // Persist session state on step/index changes
  useEffect(() => {
    if (sessionId) {
      saveSessionState({
        sessionId,
        currentStep,
        candidateName,
        selectedJob,
        screeningResult,
        questions,
        currentQuestionIndex,
      })
    }
  }, [sessionId, currentStep, candidateName, selectedJob, screeningResult, questions, currentQuestionIndex])

  // Initialize camera and microphone when entering precheck/calibration/interview
  useEffect(() => {
    let active = true
    if (['precheck', 'calibration', 'interview'].includes(currentStep)) {
      async function startMedia() {
        if (mediaStream) return
        try {
          const stream = await navigator.mediaDevices.getUserMedia({
            video: { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 } },
            audio: { echoCancellation: true, noiseSuppression: false, autoGainControl: false },
          })
          if (active) {
            setMediaStream(stream)
            // Initialize live gaze detector with stream
            if (liveGazeDetectorRef.current) {
              const videoEl = document.createElement('video')
              videoEl.srcObject = stream
              videoEl.muted = true
              videoEl.play().catch(() => {})
              liveGazeDetectorRef.current.start(videoEl)
            }
          }
        } catch (err) {
          console.warn('getUserMedia error:', err)
        }
      }
      startMedia()
    }

    return () => {
      active = false
    }
  }, [currentStep, mediaStream])

  // Cleanup media stream when returning to select or report
  useEffect(() => {
    if (['select', 'screening', 'report'].includes(currentStep) && mediaStream) {
      mediaStream.getTracks().forEach((t) => t.stop())
      setMediaStream(null)
      if (liveGazeDetectorRef.current) {
        liveGazeDetectorRef.current.stop()
      }
    }
  }, [currentStep])

  // Change preset
  const handleSelectPreset = (presetId) => {
    setActivePreset(presetId)
    if (liveGazeDetectorRef.current) {
      liveGazeDetectorRef.current.setPreset(presetId)
    }
  }

  // Submit resume screening
  const handleSubmitScreening = async () => {
    if (!selectedJob || !resumeFile) return
    setLoadingScreening(true)
    setScreeningError('')
    const formData = new FormData()
    formData.append('file', resumeFile)
    formData.append('job_id', selectedJob.id)
    if (candidateName) formData.append('candidate_name', candidateName)

    try {
      let res = await authFetch('/api/resume/screen', {
        method: 'POST',
        body: formData,
      })
      if (!res.ok && res.status === 404) {
        // Fallback to /api/resume/upload if needed
        res = await authFetch('/api/resume/upload', {
          method: 'POST',
          body: formData,
        })
      }
      if (!res.ok) {
        let message = 'Screening request rejected by server.'
        try {
          const errJson = await res.json()
          message = extractApiErrorMessage(res.status, errJson, message)
        } catch {
          const errText = await res.text().catch(() => '')
          if (errText) message = errText
        }
        throw new Error(message)
      }
      const data = await res.json()
      setScreeningResult(data)
      setSessionId(data.session_id)
      setCurrentStep('screening')
    } catch (e) {
      console.error('Screening submission error:', e)
      setScreeningError(e.message || 'Unable to process resume file. Please upload a valid PDF, DOCX, or TXT resume.')
    } finally {
      setLoadingScreening(false)
    }
  }

  // Proceed from screening to precheck
  const handleProceedFromScreening = () => {
    setCurrentStep('precheck')
  }

  // Proceed from precheck to calibration
  const handleProceedToCalibration = () => {
    setCurrentStep('calibration')
  }

  // Finish calibration and start interview
  const handleCalibrationComplete = async (baseline) => {
    setCalibrationData(baseline)
    try {
      // Start session on backend with calibration baseline and preset
      const res = await authFetch(`/api/interview/${sessionId}/start`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          calibration: baseline,
          preset_name: activePreset,
        }),
      })
      if (!res.ok) throw new Error('Failed to start interview session on server')
      const data = await res.json()
      setQuestions(data.questions || [])
      setCurrentQuestionIndex(0)

      // Start recording media
      startRecording()

      setCurrentStep('interview')
    } catch (e) {
      console.error('Start interview error:', e)
      alert('Failed to start interview. Please retry.')
    }
  }

  // Start MediaRecorder
  const startRecording = () => {
    if (!mediaStream) return
    recordedChunksRef.current = []
    let mimeType = 'video/webm;codecs=vp9,opus'
    if (!MediaRecorder.isTypeSupported(mimeType)) {
      mimeType = 'video/webm;codecs=vp8,opus'
      if (!MediaRecorder.isTypeSupported(mimeType)) {
        mimeType = 'video/webm'
      }
    }

    try {
      const recorder = new MediaRecorder(mediaStream, {
        mimeType,
        videoBitsPerSecond: 1500000, // 1.5 Mbps => ~117 MB per 10 min (83 MB headroom under 200 MB cap)
        audioBitsPerSecond: 64000,
      })
      recorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) {
          recordedChunksRef.current.push(e.data)
        }
      }
      recorder.start(1000)
      mediaRecorderRef.current = recorder
    } catch (e) {
      console.warn('Failed to start MediaRecorder:', e)
    }
  }

  // Answer submit from InterviewRoom
  const handleNextQuestion = async ({ qIndex, transcript, startTime, endTime, ttsWindows, followUpOrder, awaitingFollowUp }) => {
    const { order, next } = answerPosition(qIndex, followUpOrder, awaitingFollowUp)
    if (!sessionId) return
    try {
      await authFetch(`/api/interview/${sessionId}/question/${order}/answer`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          transcript: transcript || '',
          start_time_sec: startTime,
          end_time_sec: endTime,
          tts_windows: ttsWindows || [],
        }),
      })
    } catch (e) {
      console.warn(`Failed to submit answer for question ${qIndex}:`, e)
    }

    if (next !== null && next < questions.length) {
      setCurrentQuestionIndex(next)
    }
  }

  // Finish interview -> stop recorder -> upload recording -> trigger analysis
  const handleFinishInterview = async () => {
    setCurrentStep('processing')
    setProcessingStatus({ stage: 'Finalizing and compressing recording...', video_pct: 10, audio_pct: 10 })

    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
      mediaRecorderRef.current.stop()
      await new Promise((resolve) => {
        mediaRecorderRef.current.onstop = resolve
      })
    }

    // Build WebM blob
    const blob = new Blob(recordedChunksRef.current, { type: 'video/webm' })

    try {
      setProcessingStatus({ stage: 'Uploading session video (chunked 5 MB parts)...', video_pct: 5, audio_pct: 5 })
      await uploadRecordingChunked({
        sessionId,
        blob,
        fetchFn: authFetch,
        onProgress: ({ partIndex, totalParts, pct }) => {
          const stagePct = Math.max(5, Math.min(35, Math.round(5 + (pct / 100) * 30)))
          setProcessingStatus({
            stage: `Uploading recording (${partIndex + 1}/${totalParts} parts, ${pct}%)...`,
            video_pct: stagePct,
            audio_pct: stagePct,
          })
        },
      })

      // Trigger analysis pipeline strictly AFTER finalize returned res.ok
      setProcessingStatus({ stage: 'Launching parallel video and audio pipelines...', video_pct: 35, audio_pct: 35 })
      const runRes = await authFetch(`/api/analysis/${sessionId}/run`, { method: 'POST' })
      if (!runRes.ok) {
        throw new Error(`Failed to start analysis pipeline (HTTP ${runRes.status}).`)
      }

      // Poll analysis status with backoff
      pollAnalysisStatus(0, 0)
    } catch (e) {
      console.error('Recording upload error:', e)
      setProcessingStatus({
        viewState: 'failed',
        stage: `Upload failed: ${e?.message || 'network error'}. Please check connection and retry.`,
        error: e?.message || 'network error',
        video_pct: 0,
        audio_pct: 0,
      })
    }
  }

  const pollTimerRef = useRef(null)

  const stopPolling = () => {
    if (pollTimerRef.current) {
      clearTimeout(pollTimerRef.current)
      pollTimerRef.current = null
    }
  }

  useEffect(() => () => stopPolling(), [])

  // Retry failed or stalled analysis (P3 / FE-1)
  const handleRetryAnalysis = async () => {
    if (!sessionId) return
    stopPolling()
    setProcessingStatus({ viewState: 'running', stage: 'Re-queueing analysis job...', video_pct: 0, audio_pct: 0, error: null })
    try {
      const res = await authFetch(`/api/analysis/${sessionId}/retry`, { method: 'POST' })
      if (!res.ok) throw new Error(`Retry request failed (HTTP ${res.status}).`)
      pollAnalysisStatus(0, 0)
    } catch (err) {
      setProcessingStatus({
        viewState: 'failed',
        stage: 'Could not retry analysis.',
        error: err?.message || 'Retry failed.',
        video_pct: 0,
        audio_pct: 0,
      })
    }
  }

  // Poll analysis status with exponential backoff (1.5s -> 5s); NEVER silently load report on errors/FAILED
  const pollAnalysisStatus = (attempt = 0, failCount = 0) => {
    stopPolling()
    const delay = nextPollDelayMs(attempt)
    pollTimerRef.current = setTimeout(async () => {
      try {
        const res = await authFetch(`/api/analysis/${sessionId}/status`)
        if (res.ok) {
          const status = await res.json()
          const vPct = status.video_pct !== undefined ? status.video_pct : Math.round((status.video_progress || 0) * 100)
          const aPct = status.audio_pct !== undefined ? status.audio_pct : Math.round((status.audio_progress || 0) * 100)
          const classified = classifyAnalysisStatus(status)
          setProcessingStatus({
            viewState: classified.viewState,
            stage: classified.message,
            error: status.error || (classified.viewState === 'failed' ? classified.message : null),
            video_pct: vPct,
            audio_pct: aPct,
          })

          if (classified.viewState === 'completed') {
            stopPolling()
            loadFinalReport()
            return
          }
          if (classified.terminal) {
            stopPolling()
            return
          }
          pollAnalysisStatus(attempt + 1, 0)
        } else {
          const nextFails = failCount + 1
          if (nextFails >= POLL_MAX_CONSECUTIVE_ERRORS) {
            stopPolling()
            setProcessingStatus((prev) => ({
              ...prev,
              viewState: 'failed',
              stage: 'Unable to check analysis status.',
              error: `Status polling failed after ${nextFails} attempts (HTTP ${res.status}).`,
            }))
            return
          }
          pollAnalysisStatus(attempt + 1, nextFails)
        }
      } catch (e) {
        const nextFails = failCount + 1
        if (nextFails >= POLL_MAX_CONSECUTIVE_ERRORS) {
          stopPolling()
          setProcessingStatus((prev) => ({
            ...prev,
            viewState: 'failed',
            stage: 'Network error while checking analysis status.',
            error: e?.message || 'Status polling stopped due to repeated network errors.',
          }))
          return
        }
        pollAnalysisStatus(attempt + 1, nextFails)
      }
    }, delay)
  }

  // Load final evaluation report
  const loadFinalReport = async (retries = 3) => {
    try {
      const res = await authFetch(`/api/report/${sessionId}`)
      if (res.ok) {
        const data = await res.json()
        setReportData(data)
        setCurrentStep('report')
        if (sessionId) navigate(`/report/${sessionId}`)
        return
      }
    } catch (e) {
      console.warn('Failed to load report attempt:', e)
    }

    if (retries > 1) {
      setTimeout(() => loadFinalReport(retries - 1), 2000)
    } else {
      setCurrentStep('report')
      if (sessionId) navigate(`/report/${sessionId}`)
    }
  }

  // Delete data action
  const handleDeleteData = async () => {
    if (!window.confirm('Are you sure you want to permanently delete this interview recording and all associated data?')) return
    try {
      await authFetch(`/api/interview/${sessionId}`, { method: 'DELETE' })
      alert('All session recordings and evaluation data have been permanently erased.')
      handleResetSession()
    } catch (e) {
      console.warn('Delete data error:', e)
    }
  }

  // Retry with different questions rotated from knapsack pool
  const handleRetryDifferentQuestions = async () => {
    if (!sessionId) return
    handleCalibrationComplete(calibrationData || {})
  }

  const handleStartFromSavedResume = async (resumeId, jobId) => {
    const chosenJob = jobs.find((j) => j.id === jobId) || selectedJob || { id: jobId, title: jobId }
    setSelectedJob(chosenJob)
    setLoadingScreening(true)
    setScreeningError('')
    try {
      const fd = new FormData()
      fd.append('job_id', jobId)
      const res = await authFetch(`/api/resumes/${resumeId}/start-session`, {
        method: 'POST',
        body: fd,
      })
      const data = await res.json()
      if (!res.ok) throw new Error(extractApiErrorMessage(res.status, data, 'Could not start screening from saved resume.'))
      setScreeningResult(data)
      setSessionId(data.session_id)
      if (data.job_title) {
        setSelectedJob((prev) => ({
          ...(prev || {}),
          id: data.role_family_id || data.job_id || jobId,
          title: data.job_title,
          company: data.company || prev?.company || '',
        }))
      }
      setCandidateName(data.candidate_name || currentUser?.full_name || '')
      setCurrentStep('screening')
      setScreeningError('')
      navigate('/')
    } catch (err) {
      const msg = err.message || 'Failed to launch saved-resume screening.'
      setScreeningError(msg)
      setBannerError(msg)
    } finally {
      setLoadingScreening(false)
    }
  }

  return (
    <ErrorBoundary onReset={handleResetSession}>
      <div className="min-h-screen bg-[#F4F0EA] text-slate-900 flex flex-col font-sans selection:bg-[#FFE600] selection:text-black">
        <BrowserSupportBanner />

        <Navbar
          steps={STEPS}
          currentStep={currentStep}
          onStepClick={(s) => {
            if (currentStep === 'report' || currentStep === 'select') {
              setCurrentStep(s)
            }
          }}
          activePreset={activePreset}
          onOpenSettings={() => setIsSettingsOpen(true)}
          onOpenDashboard={() => setIsDashboardOpen(true)}
          currentUser={currentUser}
          authEnabled={authEnabled}
          currentPath={pathname}
          onNavigate={navigate}
          onLogout={handleLogout}
          onboardingLocked={isCandidateOnboardingLocked}
        />

        <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-8">
          {bannerError && (
            <div
              role="alert"
              className="mb-6 bg-[#FFE600] border-[3px] border-black shadow-[4px_4px_0px_#000] p-4 flex items-start justify-between gap-4"
            >
              <div className="flex items-start gap-3">
                <ShieldAlert className="w-5 h-5 shrink-0 mt-0.5 text-black" />
                <p className="text-sm font-bold text-black">{bannerError}</p>
              </div>
              <button
                type="button"
                onClick={() => setBannerError('')}
                className="text-xs font-black uppercase px-2 py-1 border-2 border-black bg-white hover:bg-slate-100 shrink-0"
              >
                Dismiss
              </button>
            </div>
          )}
          {!authReady && (
            <div className="py-16 text-center font-black uppercase text-sm">
              Initializing PLUTO vProctor session...
            </div>
          )}

          {authReady && (routeGuard.view === 'login' || routeGuard.view === 'register' || routeGuard.view === 'verify-otp' || routeGuard.view === 'forgot-password' || routeGuard.view === 'reset-password') && (
            <CandidateAuthPage
              mode={routeGuard.view}
              demoEnabled={demoCredentialsEnabled}
              onNavigate={navigate}
              onAuthSuccess={(user, authMode) => {
                setCurrentUser(user)
                setCandidateName(user.full_name || '')
                if (typeof window !== 'undefined' && window.localStorage) {
                  try { window.localStorage.setItem('pluto_user', JSON.stringify(user)) } catch {}
                }
                broadcastAuthEvent({ type: 'LOGIN', user })
                if (authMode === 'register') {
                  setOnboardingStatus({
                    checked: true,
                    complete: false,
                    profileCompleted: false,
                    hasActiveResume: false,
                    activeResume: null,
                  })
                  navigate('/profile?onboarding=1')
                } else {
                  navigate(user.role === 'admin' || user.role === 'super_admin' ? '/admin' : '/')
                }
              }}
            />
          )}

          {authReady && routeGuard.view === 'admin-login' && (
            <AdminLoginPage
              onNavigate={navigate}
              onAuthSuccess={(user) => {
                setCurrentUser(user)
                if (typeof window !== 'undefined' && window.localStorage) {
                  try { window.localStorage.setItem('pluto_user', JSON.stringify(user)) } catch {}
                }
                broadcastAuthEvent({ type: 'LOGIN', user })
                navigate('/admin')
              }}
            />
          )}

          <ErrorBoundary key={routeGuard.view} onReset={() => navigate('/')}>
            <Suspense fallback={<RouteFallback />}>
              {authReady && routeGuard.view === 'admin' && (
            <AdminConsolePage
              currentUser={currentUser}
              onNavigate={navigate}
              onOpenSettings={() => setIsSettingsOpen(true)}
            />
          )}

          {authReady && routeGuard.view === 'profile' && (
            <CandidateProfilePage
              onNavigate={navigate}
              onboardingRequired={isCandidateOnboardingLocked}
              onResumeUploaded={(resumeSummary) => {
                setOnboardingStatus((prev) => ({
                  ...prev,
                  checked: true,
                  hasActiveResume: true,
                  activeResume: resumeSummary,
                  complete: Boolean(prev.profileCompleted),
                }))
              }}
              onProfileSaved={(p, meta) => {
                if (p?.full_name) setCandidateName(p.full_name)
                if (meta) {
                  setOnboardingStatus({
                    checked: true,
                    complete: Boolean(meta.onboardingComplete),
                    profileCompleted: Boolean(p?.profile_completed),
                    hasActiveResume: Boolean(meta.hasActiveResume),
                    activeResume: meta.activeResume || onboardingStatus.activeResume,
                  })
                }
              }}
              onStartInterviewFromSaved={handleStartFromSavedResume}
              onSelectJobForInterview={(jobId) => {
                if (onboardingStatus.activeResume) {
                  handleStartFromSavedResume(onboardingStatus.activeResume.id, jobId)
                  return
                }
                const matched = jobs.find((j) => j.id === jobId)
                if (matched) setSelectedJob(matched)
                setCurrentStep('select')
                navigate('/')
              }}
            />
          )}

          {authReady && routeGuard.view === 'resumes' && (
            <ResumeLibraryPage
              jobs={jobs}
              onStartInterviewFromSaved={handleStartFromSavedResume}
            />
          )}

          {authReady && routeGuard.view === 'recommendations' && (
            <RecommendationsPage
              onNavigate={navigate}
              onSelectJobForInterview={(jobId) => {
                if (onboardingStatus.activeResume) {
                  handleStartFromSavedResume(onboardingStatus.activeResume.id, jobId)
                  return
                }
                const matched = jobs.find((j) => j.id === jobId)
                if (matched) setSelectedJob(matched)
                setCurrentStep('select')
                navigate('/')
              }}
            />
          )}

          {authReady && routeGuard.view === 'roadmap' && (
            <LearningRoadmapPage
              onNavigate={navigate}
            />
          )}

          {authReady && routeGuard.view === 'rooms-join' && (
            <RoomJoinPage
              onJoinedRoom={(rId) => navigate(`/rooms/${rId}`)}
              onNavigate={navigate}
            />
          )}

          {authReady && routeGuard.view === 'live-room' && (
            <HostedRoomContainer
              roomId={pathname.split('/rooms/')[1]?.replace(/\/+$/, '')}
              currentUser={currentUser}
              onLeaveRoom={() => navigate('/')}
              onNavigate={navigate}
            />
          )}

          {authReady && routeGuard.view === 'report' && (
            <StandaloneReportContainer
              sessionId={routeGuard.sessionId}
              cachedReportData={sessionId === routeGuard.sessionId ? reportData : null}
              onReportLoaded={(loaded) => {
                setReportData(loaded)
                setSessionId(routeGuard.sessionId)
              }}
              onDeleteData={handleDeleteData}
              onResetSession={handleResetSession}
              onRetryDifferentQuestions={handleRetryDifferentQuestions}
              onNavigate={navigate}
            />
          )}

          {authReady && routeGuard.view === 'practice' && (
            <>
              {/* STEP 1: Role Selection & Resume Upload */}
              {currentStep === 'select' && (
                <RoleSelectStep
                  jobs={jobs}
                  selectedJob={selectedJob}
                  onSelectJob={setSelectedJob}
                  resumeFile={resumeFile}
                  onResumeChange={(f) => {
                    setResumeFile(f)
                    setScreeningError('')
                  }}
                  savedResume={onboardingStatus.activeResume}
                  candidateName={candidateName}
                  onCandidateNameChange={setCandidateName}
                  onSubmitScreening={handleSubmitScreening}
                  onSubmitWithSavedResume={handleStartFromSavedResume}
                  loading={loadingScreening}
                  error={screeningError}
                  currentUser={currentUser}
                  onNavigate={navigate}
                />
              )}

              {/* STEP 2: Screening Fit & Consent */}
              {currentStep === 'screening' && (
                <ScreeningStep
                  screeningResult={screeningResult}
                  selectedJob={selectedJob}
                  candidateName={candidateName}
                  consentChecked={consentChecked}
                  onConsentChange={setConsentChecked}
                  onProceed={handleProceedFromScreening}
                  onBack={() => setCurrentStep('select')}
                />
              )}

              {/* STEP 3: System Pre-Flight Check */}
              {currentStep === 'precheck' && (
                <SystemCheckStep
                  stream={mediaStream}
                  onProceed={handleProceedToCalibration}
                  onBack={() => setCurrentStep('screening')}
                />
              )}

              {/* STEP 4: Gaze Baseline Calibration */}
              {currentStep === 'calibration' && (
                <CalibrationStep
                  stream={mediaStream}
                  liveDetector={liveGazeDetectorRef.current}
                  onCalibrationComplete={handleCalibrationComplete}
                  onBack={() => setCurrentStep('precheck')}
                />
              )}

              {/* STEP 5: Live Mock Interview Experience */}
              {currentStep === 'interview' && (
                <InterviewRoom
                  sessionId={sessionId}
                  candidateName={candidateName}
                  jobTitle={selectedJob?.title}
                  company={selectedJob?.company}
                  questions={questions}
                  currentQuestionIndex={currentQuestionIndex}
                  onNextQuestion={handleNextQuestion}
                  onFinishInterview={handleFinishInterview}
                  stream={mediaStream}
                  liveDetector={liveGazeDetectorRef.current}
                  activePreset={activePreset}
                />
              )}

              {/* STEP 6: Pipeline Processing */}
              {currentStep === 'processing' && (
                <ProcessingStep
                  processingStatus={processingStatus}
                  sessionId={sessionId}
                  onRetryAnalysis={handleRetryAnalysis}
                />
              )}

              {/* STEP 7: Comprehensive Report & Scrubber */}
              {currentStep === 'report' && (
                <ReportView
                  reportData={reportData}
                  sessionId={sessionId}
                  onDeleteData={handleDeleteData}
                  onResetSession={handleResetSession}
                  onRetryDifferentQuestions={handleRetryDifferentQuestions}
                />
              )}
            </>
          )}
            </Suspense>
          </ErrorBoundary>
        </main>

        {/* Candidate Past Sessions Drawer */}
        <Suspense fallback={null}>
          {isDashboardOpen && (
            <CandidateDashboard
              isOpen={isDashboardOpen}
              onClose={() => setIsDashboardOpen(false)}
              currentUser={currentUser}
              authEnabled={authEnabled}
              onNavigate={navigate}
              onLoadPastReport={(pastSid) => {
                setSessionId(pastSid)
                setIsDashboardOpen(false)
                navigate(`/report/${pastSid}`)
              }}
            />
          )}

          {/* Proctoring Settings Modal */}
          {isSettingsOpen && (
            <SettingsModal
              isOpen={isSettingsOpen}
              onClose={() => setIsSettingsOpen(false)}
              activePreset={activePreset}
              onSelectPreset={handleSelectPreset}
            />
          )}
        </Suspense>
      </div>
    </ErrorBoundary>
  )
}

function HostedRoomContainer({ roomId, currentUser, onLeaveRoom, onNavigate }) {
  const [snapshot, setSnapshot] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [admitted, setAdmitted] = useState(false)

  useEffect(() => {
    let active = true
    async function load() {
      try {
        const res = await authFetch(`/api/rooms/${roomId}/snapshot`)
        if (!res.ok) {
          const body = await res.json().catch(() => ({}))
          setError(body.detail || 'Access to room forbidden or room not found.')
          return
        }
        const data = await res.json()
        if (active) setSnapshot(data)
      } catch {
        if (active) setError('Network error fetching room state.')
      } finally {
        if (active) setLoading(false)
      }
    }
    load()
    return () => {
      active = false
    }
  }, [roomId])

  if (loading) {
    return (
      <div className="p-12 text-center font-black uppercase text-sm text-gray-500 animate-pulse">
        Connecting to hosted room...
      </div>
    )
  }

  if (error) {
    return (
      <div className="max-w-md mx-auto p-6 bg-[#FECDD3] border-2 border-black rounded-2xl text-center space-y-4 shadow-[4px_4px_0px_0px_#000]">
        <h2 className="text-base font-black uppercase text-red-950">Room Access Blocked</h2>
        <p className="text-xs font-bold text-red-900">{error}</p>
        <button
          type="button"
          onClick={onLeaveRoom}
          className="px-4 py-2 bg-black text-white rounded-xl text-xs font-black uppercase hover:bg-gray-800"
        >
          Return Home
        </button>
      </div>
    )
  }

  const isAdmin = currentUser?.role === 'admin' || currentUser?.role === 'super_admin'
  if (snapshot?.status === 'LOBBY' && !isAdmin && !admitted) {
    return (
      <WaitingRoom
        roomSnapshot={snapshot}
        onAdmitted={() => setAdmitted(true)}
        onLeave={onLeaveRoom}
      />
    )
  }

  return (
    <LiveInterviewRoom
      roomId={roomId}
      currentUser={currentUser}
      onLeaveRoom={onLeaveRoom}
      onNavigate={onNavigate}
    />
  )
}

function StandaloneReportContainer({
  sessionId,
  cachedReportData,
  onReportLoaded,
  onDeleteData,
  onResetSession,
  onRetryDifferentQuestions,
  onNavigate,
}) {
  const [data, setData] = useState(
    cachedReportData && (cachedReportData.session_id === sessionId || cachedReportData.id === sessionId)
      ? cachedReportData
      : null,
  )
  const [loading, setLoading] = useState(!data)
  const [error, setError] = useState(null)
  const [statusCode, setStatusCode] = useState(200)

  useEffect(() => {
    if (cachedReportData && (cachedReportData.session_id === sessionId || cachedReportData.id === sessionId)) {
      setData(cachedReportData)
      setLoading(false)
      setError(null)
      return undefined
    }

    let active = true
    setLoading(true)
    setError(null)

    async function fetchReport() {
      try {
        const res = await authFetch(`/api/report/${sessionId}`)
        if (!active) return

        if (!res.ok) {
          setStatusCode(res.status)
          const body = await res.json().catch(() => ({}))
          const detail = body.detail || body.error?.message
          if (res.status === 403) {
            setError(detail || 'Access Forbidden: You do not have permission to view this interview report.')
          } else if (res.status === 404) {
            setError(detail || `Report Not Found: No evaluation dossier was found for session "${sessionId}".`)
          } else {
            setError(detail || 'An unexpected error occurred loading the report dossier.')
          }
          return
        }

        const reportJson = await res.json()
        if (active) {
          setData(reportJson)
          if (onReportLoaded) onReportLoaded(reportJson)
        }
      } catch (err) {
        if (active) {
          setError(err.message || 'Network error fetching interview evaluation report.')
        }
      } finally {
        if (active) setLoading(false)
      }
    }

    fetchReport()
    return () => {
      active = false
    }
  }, [sessionId, cachedReportData, onReportLoaded])

  if (loading) {
    return (
      <div className="max-w-md mx-auto text-center py-20 space-y-6">
        <div className="w-16 h-16 bg-[#FFE600] border-[3px] border-black rounded-2xl text-black mx-auto flex items-center justify-center shadow-[5px_5px_0px_0px_#000] animate-bounce">
          <FileText className="w-8 h-8 stroke-[2.5]" />
        </div>
        <h2 className="text-2xl font-black text-black uppercase tracking-tight">
          Retrieving Forensic Dossier
        </h2>
        <p className="text-xs font-bold text-slate-600">
          Loading evaluation telemetry and scoring records for session {sessionId}...
        </p>
      </div>
    )
  }

  if (error) {
    return (
      <div className="max-w-md mx-auto p-8 bg-[#FECDD3] border-[3px] border-black rounded-3xl text-center space-y-4 shadow-[6px_6px_0px_0px_#000]">
        <div className="w-12 h-12 bg-white border-2 border-black rounded-2xl mx-auto flex items-center justify-center shadow-[2px_2px_0px_0px_#000]">
          <ShieldAlert className="w-6 h-6 text-red-600 stroke-[2.5]" />
        </div>
        <h2 className="text-lg font-black uppercase text-red-950">
          {statusCode === 403 ? 'Access Denied' : statusCode === 404 ? 'Report Not Found' : 'Error Loading Report'}
        </h2>
        <p className="text-xs font-bold text-red-900 leading-relaxed">{error}</p>
        <div className="pt-2 flex justify-center space-x-3">
          <button
            type="button"
            onClick={() => onNavigate('/')}
            className="px-4 py-2 bg-black text-white border-2 border-black rounded-xl text-xs font-black uppercase shadow-[2px_2px_0px_0px_#000] hover:bg-gray-800"
          >
            Return to Home
          </button>
          {statusCode !== 403 && statusCode !== 404 && (
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="px-4 py-2 bg-[#FFE600] text-black border-2 border-black rounded-xl text-xs font-black uppercase shadow-[2px_2px_0px_0px_#000] hover:bg-yellow-400"
            >
              Retry
            </button>
          )}
        </div>
      </div>
    )
  }

  return (
    <ReportView
      reportData={data}
      sessionId={sessionId}
      onDeleteData={onDeleteData}
      onResetSession={onResetSession}
      onRetryDifferentQuestions={onRetryDifferentQuestions}
    />
  )
}
