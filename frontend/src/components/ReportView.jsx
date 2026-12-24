import React, { useState, useRef, useEffect } from 'react'
import { authFetch } from '../utils/authClient'
import {
  FileText,
  Video,
  Clock,
  Download,
  Trash2,
  RotateCcw,
  CheckCircle2,
  AlertTriangle,
  Sparkles,
  ChevronDown,
  Check,
  X,
  Shuffle,
  ShieldAlert,
} from 'lucide-react'

export function ReportView({
  reportData,
  sessionId,
  onDeleteData,
  onResetSession,
  onRetryDifferentQuestions,
}) {
  const [expandedQuestion, setExpandedQuestion] = useState(0)
  const [videoSrcUrl, setVideoSrcUrl] = useState(null)
  const [downloadingPdf, setDownloadingPdf] = useState(false)
  const [pdfError, setPdfError] = useState('')
  const videoRef = useRef(null)

  useEffect(() => {
    if (!sessionId) return undefined
    let active = true
    let objectUrl = null
    authFetch(`/api/interview/${sessionId}/video`)
      .then((res) => (res.ok ? res.blob() : null))
      .then((blob) => {
        if (!active || !blob) return
        objectUrl = URL.createObjectURL(blob)
        setVideoSrcUrl(objectUrl)
      })
      .catch(() => {})
    return () => {
      active = false
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [sessionId])

  const handleDownloadPdf = async () => {
    if (!sessionId) return
    setDownloadingPdf(true)
    setPdfError('')
    try {
      const res = await authFetch(`/api/report/${sessionId}/pdf`)
      if (!res.ok) throw new Error('Unable to export PDF')
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `PLUTO_vProctor_Report_${sessionId}.pdf`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
    } catch (e) {
      setPdfError(e.message || 'Failed to download PDF report.')
    } finally {
      setDownloadingPdf(false)
    }
  }

  if (!reportData) {
    return (
      <div className="max-w-md mx-auto text-center py-20 space-y-6">
        <div className="w-16 h-16 bg-[#FFE600] border-[3px] border-black rounded-2xl text-black mx-auto flex items-center justify-center shadow-[5px_5px_0px_0px_#000] animate-bounce">
          <FileText className="w-8 h-8 stroke-[2.5]" />
        </div>
        <h2 className="text-2xl font-black text-black uppercase tracking-tight">
          Compiling Forensic Report
        </h2>
        <p className="text-xs font-bold text-slate-600">
          Aggregating telemetry, question grading, and monotonic scoring records for session {sessionId || 'active'}.
        </p>
        <button
          onClick={() => window.location.reload()}
          className="px-6 py-2.5 bg-[#FFE600] hover:bg-[#ffd700] border-2 border-black rounded-xl font-black text-xs uppercase shadow-[3px_3px_0px_0px_#000] hover:-translate-y-0.5 active:translate-y-0.5"
        >
          Reload Dossier
        </button>
      </div>
    )
  }

  // Format seconds as mm:ss
  const formatSeconds = (sec) => {
    if (sec === null || sec === undefined) return '00:00'
    const m = Math.floor(sec / 60)
    const s = Math.floor(sec % 60)
    return `${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`
  }

  // Seek video playback
  const seekVideo = (seconds) => {
    if (videoRef.current) {
      videoRef.current.currentTime = Math.max(0, seconds)
      videoRef.current.play().catch(() => {})
    }
  }

  const categoryScores = reportData.category_scores || {}
  const domainBreakdown = Array.isArray(reportData.domain_breakdown)
    ? reportData.domain_breakdown
    : Array.isArray(reportData.summary?.domain_breakdown)
    ? reportData.summary.domain_breakdown
    : []
  const skillBreakdown = Array.isArray(reportData.skill_breakdown)
    ? reportData.skill_breakdown
    : Array.isArray(reportData.summary?.skill_breakdown)
    ? reportData.summary.skill_breakdown
    : []
  const reportDateRaw = reportData.created_at || reportData.timestamp
  const reportDateText = reportDateRaw ? new Date(reportDateRaw).toLocaleDateString() : '--'

  const masteryStyle = (level) => {
    if (level === 'Strong') return 'bg-[#A7F3D0] text-emerald-950'
    if (level === 'Proficient') return 'bg-[#BAE6FD] text-sky-950'
    if (level === 'Developing') return 'bg-[#FEF08A] text-amber-950'
    if (level === 'Gap') return 'bg-[#FECDD3] text-red-950'
    return 'bg-[#E5E7EB] text-slate-700'
  }

  const barColor = (score) => {
    if (score === null || score === undefined) return 'bg-slate-300'
    if (score >= 80) return 'bg-emerald-500'
    if (score >= 65) return 'bg-sky-500'
    if (score >= 45) return 'bg-amber-400'
    return 'bg-rose-500'
  }

  return (
    <div className="space-y-8 pb-12">
      {/* Report Header Hero */}
      <div className="bg-white border-[3px] border-black rounded-3xl p-6 sm:p-8 shadow-[7px_7px_0px_0px_#000] flex flex-col md:flex-row items-center justify-between gap-6">
        <div className="space-y-2 text-center md:text-left">
          <div className="inline-block px-3 py-1 bg-[#FDE047] text-black border-2 border-black font-black text-xs uppercase rounded shadow-[2px_2px_0px_0px_#000]">
            Official Evaluation Dossier
          </div>
          <h1 className="text-3xl sm:text-4xl font-black text-black tracking-tight uppercase">
            {reportData.candidate_name || 'Candidate Report'}
          </h1>
          <p className="text-xs sm:text-sm font-bold text-slate-600 flex flex-wrap items-center justify-center md:justify-start gap-2">
            <span className="text-black font-black">{reportData.job_title}</span>
            <span>•</span>
            <span>{reportData.company}</span>
            <span>•</span>
            <span>{reportDateText}</span>
          </p>
          {/* FE-7: transparent scoring mode & ASR provider badges */}
          {(() => {
            const scoringMode = reportData.scoring_mode || reportData.summary?.scoring_mode || null
            const scoringNote = reportData.scoring_mode_note || reportData.summary?.scoring_mode_note || null
            const asrProvider = reportData.asr_provider || reportData.summary?.asr_provider || null
            if (!scoringMode && !asrProvider) return null
            const modeLabel =
              scoringMode === 'llm'
                ? 'Scoring: Hybrid LLM'
                : scoringMode === 'mixed'
                ? 'Scoring: Mixed (Partial Fallback)'
                : 'Scoring: Algorithmic Fallback'
            const modeClass =
              scoringMode === 'llm'
                ? 'bg-[#DCFCE7] text-emerald-950'
                : 'bg-[#FEF08A] text-amber-950'
            return (
              <div className="space-y-1.5 pt-1">
                <div className="flex flex-wrap items-center justify-center md:justify-start gap-2">
                  {scoringMode && (
                    <span className={`px-2 py-0.5 border border-black rounded text-[10px] font-black uppercase ${modeClass}`}>
                      {modeLabel}
                    </span>
                  )}
                  {asrProvider && (
                    <span className="px-2 py-0.5 bg-[#E0F2FE] text-sky-950 border border-black rounded text-[10px] font-black uppercase">
                      ASR: {asrProvider}
                    </span>
                  )}
                </div>
                {scoringNote && (
                  <p className="text-[11px] font-bold text-amber-900">{scoringNote}</p>
                )}
              </div>
            )
          })()}
        </div>

        {/* Rubber Stamp Score & Grade */}
        <div className="flex items-center space-x-4 bg-[#F4F0EA] border-[3px] border-black px-6 py-4 rounded-2xl shadow-[4px_4px_0px_0px_#000]">
          <div className="text-center">
            <span className="text-[10px] font-black uppercase tracking-wider text-slate-600">
              Total Score
            </span>
            <div className="flex items-baseline justify-center space-x-1 mt-0.5">
              <span className="text-4xl font-black font-mono text-black">
                {reportData.overall_score !== undefined && reportData.overall_score !== null ? reportData.overall_score : 0}
              </span>
              <span className="text-sm font-black font-mono text-slate-500">/100</span>
            </div>
          </div>

          <div className="h-10 w-0.5 bg-black" />

          {/* Grade Stamp */}
          <div className="text-center">
            <span className="text-[10px] font-black uppercase tracking-wider text-slate-600">
              Grade
            </span>
            <div className="mt-0.5">
              <span className="inline-block px-3.5 py-1 bg-[#FFE600] border-2 border-black rounded-lg text-2xl font-black font-mono text-black shadow-[2px_2px_0px_0px_#000] rotate-[-3deg]">
                {reportData.grade || '--'}
              </span>
            </div>
          </div>
        </div>
      </div>

      {pdfError && (
        <div className="p-3 bg-[#FEE2E2] border-2 border-black rounded-xl text-xs font-bold text-red-950 flex items-center space-x-2">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>{pdfError}</span>
        </div>
      )}

      {/* 4 Category Score Deck */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        {/* Technical Depth */}
        <div className="bg-[#FEF9C3] border-[3px] border-black rounded-2xl p-5 shadow-[4px_4px_0px_0px_#000] space-y-1">
          <div className="flex justify-between items-center text-xs font-black uppercase text-slate-700">
            <span>Technical Depth</span>
            <span className="font-mono bg-white px-1.5 py-0.5 rounded border border-black text-[10px]">35% Wgt</span>
          </div>
          <p className="text-3xl font-black text-black font-mono pt-1">
            {categoryScores.technical_depth !== undefined ? Number(categoryScores.technical_depth).toFixed(1) : '0.0'}
            <span className="text-xs text-slate-600 font-bold ml-1">/100</span>
          </p>
        </div>

        {/* Confidence & Fluency */}
        <div className="bg-[#E0E7FF] border-[3px] border-black rounded-2xl p-5 shadow-[4px_4px_0px_0px_#000] space-y-1">
          <div className="flex justify-between items-center text-xs font-black uppercase text-slate-700">
            <span>Fluency & Confidence</span>
            <span className="font-mono bg-white px-1.5 py-0.5 rounded border border-black text-[10px]">25% Wgt</span>
          </div>
          <p className="text-3xl font-black text-black font-mono pt-1">
            {(categoryScores.communication ?? categoryScores.confidence_fluency) !== undefined
              ? Number(categoryScores.communication ?? categoryScores.confidence_fluency).toFixed(1)
              : '0.0'}
            <span className="text-xs text-slate-600 font-bold ml-1">/100</span>
          </p>
        </div>

        {/* Proctoring Integrity */}
        <div className="bg-[#FCE7F3] border-[3px] border-black rounded-2xl p-5 shadow-[4px_4px_0px_0px_#000] space-y-1">
          <div className="flex justify-between items-center text-xs font-black uppercase text-slate-700">
            <span>Proctoring Integrity</span>
            <span className="font-mono bg-white px-1.5 py-0.5 rounded border border-black text-[10px]">25% Wgt</span>
          </div>
          <p className="text-3xl font-black text-black font-mono pt-1">
            {categoryScores.proctoring_integrity !== undefined ? Number(categoryScores.proctoring_integrity).toFixed(1) : '0.0'}
            <span className="text-xs text-slate-600 font-bold ml-1">/100</span>
          </p>
        </div>

        {/* Resume Fit */}
        <div className="bg-[#DCFCE7] border-[3px] border-black rounded-2xl p-5 shadow-[4px_4px_0px_0px_#000] space-y-1">
          <div className="flex justify-between items-center text-xs font-black uppercase text-slate-700">
            <span>Resume Fit</span>
            <span className="font-mono bg-white px-1.5 py-0.5 rounded border border-black text-[10px]">15% Wgt</span>
          </div>
          <p className="text-3xl font-black text-black font-mono pt-1">
            {(categoryScores.resume_relevance ?? categoryScores.resume_fit) !== undefined
              ? Number(categoryScores.resume_relevance ?? categoryScores.resume_fit).toFixed(1)
              : '0.0'}
            <span className="text-xs text-slate-600 font-bold ml-1">/100</span>
          </p>
        </div>
      </div>

      {/* Domain-Wise Technical Knowledge Breakdown */}
      {(domainBreakdown.length > 0 || skillBreakdown.length > 0) && (
        <div className="bg-white border-[3px] border-black rounded-3xl p-6 sm:p-8 shadow-[6px_6px_0px_0px_#000] space-y-6">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b-2 border-black pb-3">
            <div>
              <h3 className="text-xl font-black uppercase text-black tracking-tight">
                Domain & Factor Technical Knowledge Breakdown
              </h3>
              <p className="text-xs font-bold text-slate-600 mt-0.5">
                Granular knowledge score for each role domain, skill area, and technical concept evaluated in this session.
              </p>
            </div>
            <span className="px-2.5 py-1 bg-[#FFE600] border-2 border-black rounded-lg text-[10px] font-black uppercase">
              {domainBreakdown.length} Domains • {skillBreakdown.length} Factors
            </span>
          </div>

          {domainBreakdown.length > 0 && (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {domainBreakdown.map((d) => (
                <div
                  key={d.domain}
                  className="p-4 bg-[#F4F0EA] border-2 border-black rounded-2xl shadow-[3px_3px_0px_0px_#000] flex flex-col justify-between space-y-3"
                >
                  <div className="space-y-2">
                    <div className="flex items-start justify-between gap-2">
                      <span className="text-sm font-black text-black leading-snug">{d.domain}</span>
                      <span className={`px-2 py-0.5 rounded border border-black text-[10px] font-black uppercase shrink-0 ${masteryStyle(d.mastery_level)}`}>
                        {d.mastery_level}
                      </span>
                    </div>

                    <div className="flex items-baseline justify-between">
                      <span className="text-2xl font-black font-mono text-black">
                        {d.score !== null && d.score !== undefined ? `${Number(d.score).toFixed(1)}%` : 'N/A'}
                      </span>
                      <span className="text-[11px] font-bold text-slate-600">
                        {d.questions_count || 0} {d.questions_count === 1 ? 'question' : 'questions'}
                      </span>
                    </div>

                    <div className="w-full h-3 bg-white border-2 border-black rounded-full overflow-hidden">
                      <div
                        className={`h-full transition-all ${barColor(d.score)}`}
                        style={{ width: `${Math.max(0, Math.min(100, d.score ?? 0))}%` }}
                      />
                    </div>
                  </div>

                  {(d.matched_keywords?.length > 0 || d.missed_keywords?.length > 0) && (
                    <div className="space-y-1.5 pt-2 border-t border-slate-300">
                      {d.matched_keywords?.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {d.matched_keywords.slice(0, 4).map((kw) => (
                            <span key={kw} className="px-1.5 py-0.5 bg-[#DCFCE7] border border-black rounded text-[10px] font-black text-emerald-950">
                              ✓ {kw}
                            </span>
                          ))}
                        </div>
                      )}
                      {d.missed_keywords?.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {d.missed_keywords.slice(0, 4).map((kw) => (
                            <span key={kw} className="px-1.5 py-0.5 bg-[#FECDD3] border border-black rounded text-[10px] font-bold text-red-950">
                              ✗ {kw}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {skillBreakdown.length > 0 && (
            <div className="space-y-3 pt-2 border-t-2 border-dashed border-black">
              <h4 className="text-xs font-black uppercase text-slate-700 tracking-wider">
                Factor & Skill-Level Mastery (SQL, Concepts, Role Competencies)
              </h4>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                {skillBreakdown.map((sk) => (
                  <div key={`${sk.source}_${sk.skill}`} className="p-3 bg-white border-2 border-black rounded-xl space-y-1.5">
                    <div className="flex items-center justify-between gap-2 text-xs">
                      <span className="font-black text-black truncate" title={sk.skill}>{sk.skill}</span>
                      <span className="font-mono font-black text-black shrink-0">
                        {sk.score !== null && sk.score !== undefined ? `${Math.round(sk.score)}%` : 'N/A'}
                      </span>
                    </div>
                    <div className="w-full h-2 bg-[#F4F0EA] border border-black rounded-full overflow-hidden">
                      <div
                        className={`h-full ${barColor(sk.score)}`}
                        style={{ width: `${Math.max(0, Math.min(100, sk.score ?? 0))}%` }}
                      />
                    </div>
                    <div className="flex items-center justify-between text-[10px] font-bold text-slate-500">
                      <span>{sk.source}</span>
                      <span className={`px-1.5 py-0.2 rounded border border-black font-black uppercase ${masteryStyle(sk.mastery_level)}`}>
                        {sk.mastery_level}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Competency Overview */}
      {reportData.radar_metrics && (
        <div className="bg-white border-[3px] border-black rounded-2xl p-5 shadow-[5px_5px_0px_0px_#000] space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-black uppercase text-black tracking-wide">
              Competency Radar & Skill Synthesis
            </h3>
            <span className="text-[10px] font-black uppercase px-2 py-0.5 rounded bg-[#FFE600] border border-black">
              Normalized 0-100
            </span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-5 gap-3">
            {[
              { label: 'Technical Accuracy', val: reportData.radar_metrics.technical_accuracy, color: 'bg-blue-400' },
              { label: 'Problem Solving', val: reportData.radar_metrics.problem_solving_depth, color: 'bg-purple-400' },
              { label: 'Communication', val: reportData.radar_metrics.communication_clarity, color: 'bg-green-400' },
              { label: 'Integrity', val: reportData.radar_metrics.proctoring_integrity, color: 'bg-pink-400' },
              { label: 'Role Fit', val: reportData.radar_metrics.role_relevance, color: 'bg-yellow-400' },
            ].map((c) => (
              <div key={c.label} className="p-3 bg-[#F4F0EA] border-2 border-black rounded-xl space-y-1.5">
                <div className="flex justify-between text-[11px] font-bold">
                  <span className="truncate">{c.label}</span>
                  <span className="font-black">{Math.round(c.val || 0)}%</span>
                </div>
                <div className="w-full h-2.5 bg-gray-200 rounded-full border border-black overflow-hidden">
                  <div
                    className={`h-full ${c.color}`}
                    style={{ width: `${Math.max(0, Math.min(100, c.val || 0))}%` }}
                  />
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Synchronized Video Playback & Deduction Timeline */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-8">
        {/* Left: Video Player */}
        <div className="lg:col-span-6 space-y-3">
          <h3 className="text-lg font-black text-black uppercase flex items-center space-x-2">
            <Video className="w-5 h-5 text-black stroke-[2.5]" />
            <span>Session Recording & Scrubber</span>
          </h3>
          <div className="bg-black border-[3px] border-black rounded-2xl overflow-hidden aspect-video shadow-[5px_5px_0px_0px_#000] relative">
            <video
              ref={videoRef}
              controls
              src={videoSrcUrl || undefined}
              className="w-full h-full object-cover"
            />
          </div>
          <div className="p-3 bg-[#FEF08A] border-2 border-black rounded-xl text-xs font-bold text-black shadow-[2px_2px_0px_0px_#000]">
            💡 <strong>Precision Scrubber:</strong> Click any deduction event on the right to jump directly to that exact second in the video.
          </div>
        </div>

        {/* Right: Traceable Deduction Timeline */}
        <div className="lg:col-span-6 space-y-3 flex flex-col">
          <div className="flex items-center justify-between">
            <h3 className="text-lg font-black text-black uppercase flex items-center space-x-2">
              <Clock className="w-5 h-5 text-black stroke-[2.5]" />
              <span>Traceable Deduction Timeline</span>
            </h3>
            <span className="px-2.5 py-1 bg-black text-[#FFE600] border border-black rounded font-mono font-black text-xs">
              Total: -{reportData.total_deductions || 0} pts
            </span>
          </div>

          <div className="bg-white border-[3px] border-black rounded-2xl p-4 shadow-[5px_5px_0px_0px_#000] flex-1 max-h-[350px] overflow-y-auto space-y-2">
            {!reportData.deduction_timeline || reportData.deduction_timeline.length === 0 ? (
              <div className="text-center py-10 font-black text-xs uppercase text-slate-500">
                Pristine record! Zero integrity infractions detected during this interview.
              </div>
            ) : (
              reportData.deduction_timeline.map((ded, i) => (
                <div
                  key={i}
                  onClick={() => seekVideo(ded.t_start !== undefined ? ded.t_start : (ded.t || 0))}
                  className="p-3 rounded-xl bg-[#F4F0EA] hover:bg-[#FEF9C3] border-2 border-black cursor-pointer flex items-center justify-between text-xs font-bold shadow-[2px_2px_0px_0px_#000] hover:-translate-y-0.5 active:translate-y-0.5 transition-all group"
                >
                  <div className="flex items-center space-x-3">
                    <span className="px-2 py-1 rounded bg-black text-[#FFE600] font-mono font-black text-[11px]">
                      {formatSeconds(ded.t_start !== undefined ? ded.t_start : (ded.t || 0))}
                    </span>
                    <div>
                      <p className="font-black text-black uppercase text-[12px]">
                        {ded.category || 'Violation Event'}
                      </p>
                      <p className="text-[11px] font-semibold text-slate-600">{ded.reason}</p>
                    </div>
                  </div>
                  <span className="font-mono font-black text-[#FF4D4D] text-sm shrink-0">
                    -{ded.points_deducted !== undefined ? ded.points_deducted : (ded.points || 0)} pts
                  </span>
                </div>
              ))
            )}
          </div>
        </div>
      </div>

      {/* Questions Review Accordion */}
      <div className="bg-white border-[3px] border-black rounded-3xl p-6 sm:p-8 shadow-[6px_6px_0px_0px_#000] space-y-4">
        <h3 className="text-2xl font-black text-black uppercase tracking-tight flex items-center space-x-2">
          <FileText className="w-6 h-6 stroke-[2.5]" />
          <span>Question-by-Question Evaluation vs Dataset Truth</span>
        </h3>
        <p className="text-xs font-bold text-slate-600">
          Evaluated using deterministic rubric scoring and authoritative reference answers from our 1,799 Q&A technical dataset.
        </p>

        <div className="space-y-3 mt-4">
          {reportData.questions_breakdown?.map((q, idx) => {
            const isOpen = expandedQuestion === idx
            return (
              <div
                key={idx}
                className="rounded-2xl border-2 border-black bg-[#F4F0EA] overflow-hidden shadow-[3px_3px_0px_0px_#000] transition-all"
              >
                <button
                  onClick={() => setExpandedQuestion(isOpen ? -1 : idx)}
                  className="w-full p-4 flex items-center justify-between text-left hover:bg-[#FEF9C3] transition-all"
                >
                  <div className="flex items-center space-x-3">
                    <span className="w-7 h-7 rounded-lg bg-black text-[#FFE600] text-xs font-black flex items-center justify-center shrink-0">
                      {idx + 1}
                    </span>
                    <div className="space-y-1">
                      <span className="text-sm font-black text-black block">{q.question}</span>
                      {(q.domain || q.skills?.length > 0) && (
                        <div className="flex flex-wrap gap-1">
                          {q.domain && (
                            <span className="px-1.5 py-0.5 bg-[#E0E7FF] border border-black rounded text-[10px] font-black uppercase text-indigo-950">
                              {q.domain}
                            </span>
                          )}
                          {q.skills?.slice(0, 3).map((sk) => (
                            <span key={sk} className="px-1.5 py-0.5 bg-white border border-black rounded text-[10px] font-bold text-slate-700">
                              {sk}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center space-x-3 shrink-0">
                    <span className="text-xs font-mono font-black px-2.5 py-1 rounded bg-white border border-black shadow-[1px_1px_0px_0px_#000]">
                      {q.score !== undefined && q.score !== null ? Number(q.score).toFixed(0) : 0}/100
                    </span>
                    <ChevronDown
                      className={`w-5 h-5 text-black stroke-[2.5] transition-transform ${
                        isOpen ? 'rotate-180' : ''
                      }`}
                    />
                  </div>
                </button>

                {isOpen && (
                  <div className="p-5 border-t-2 border-black bg-white space-y-4 text-xs font-bold">
                    {/* Candidate Spoken Transcript */}
                    <div>
                      <span className="font-black uppercase text-slate-700 tracking-wider text-[11px]">
                        Candidate Spoken Transcript:
                      </span>
                      <p className="mt-1 text-slate-900 bg-[#F4F0EA] p-3 rounded-xl border border-black font-mono text-[11px] leading-relaxed">
                        "{q.transcript || 'No spoken answer recorded.'}"
                      </p>
                    </div>

                    {/* Reference Answer */}
                    <div>
                      <span className="font-black uppercase text-emerald-800 tracking-wider text-[11px]">
                        Authoritative Dataset Ground Truth:
                      </span>
                      <p className="mt-1 text-emerald-950 bg-[#DCFCE7] p-3 rounded-xl border-2 border-black leading-relaxed">
                        "{q.reference_answer}"
                      </p>
                    </div>

                    {/* Keywords Matched/Missed */}
                    <div>
                      <span className="font-black uppercase text-slate-700 tracking-wider text-[11px]">
                        Technical Keywords Extracted:
                      </span>
                      <div className="flex flex-wrap gap-1.5 mt-1.5">
                        {q.matched_keywords?.map((kw) => (
                          <span
                            key={kw}
                            className="px-2.5 py-1 rounded-md bg-[#A7F3D0] text-black border-2 border-black text-[11px] font-black uppercase shadow-[1px_1px_0px_0px_#000] flex items-center space-x-1"
                          >
                            <Check className="w-3.5 h-3.5 stroke-[3]" />
                            <span>{kw}</span>
                          </span>
                        ))}
                        {q.missed_keywords?.map((kw) => (
                          <span
                            key={kw}
                            className="px-2.5 py-1 rounded-md bg-[#FECDD3] text-black border-2 border-black text-[11px] font-black uppercase shadow-[1px_1px_0px_0px_#000] flex items-center space-x-1"
                          >
                            <X className="w-3.5 h-3.5 stroke-[3]" />
                            <span>{kw}</span>
                          </span>
                        ))}
                      </div>
                    </div>

                    {/* Rubric Breakdown Subscores */}
                    {q.rubric_breakdown && (
                      <div className="flex flex-wrap gap-2 pt-1 text-[11px] font-bold">
                        <span className="px-2.5 py-1 rounded bg-[#E0E7FF] border border-black text-indigo-900">
                          Accuracy: <strong>{q.rubric_breakdown.technical_accuracy ?? q.score}%</strong>
                        </span>
                        <span className="px-2.5 py-1 rounded bg-[#F3E8FF] border border-black text-purple-900">
                          Depth: <strong>{q.rubric_breakdown.technical_depth ?? q.score}%</strong>
                        </span>
                        <span className="px-2.5 py-1 rounded bg-[#DCFCE7] border border-black text-emerald-900">
                          Clarity: <strong>{q.rubric_breakdown.communication_clarity ?? 0}%</strong>
                        </span>
                      </div>
                    )}

                    {/* Evaluator Feedback */}
                    <div className="text-slate-700 pt-1">
                      <span className="font-black uppercase text-black">Feedback:</span> {q.feedback}
                    </div>
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>

      {/* Executive Summary Deck */}
      {reportData.summary && (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
          <div className="bg-[#DCFCE7] border-[3px] border-black rounded-2xl p-6 shadow-[5px_5px_0px_0px_#000] space-y-3">
            <h4 className="text-sm font-black uppercase text-black flex items-center space-x-2">
              <CheckCircle2 className="w-4 h-4 text-black stroke-[2.5]" />
              <span>Candidate Strengths</span>
            </h4>
            <ul className="space-y-2 text-xs font-bold text-slate-800">
              {reportData.summary.strengths?.map((s, i) => (
                <li key={i} className="flex items-start space-x-2">
                  <span className="font-black text-black">✓</span>
                  <span>{s}</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="bg-[#FEF08A] border-[3px] border-black rounded-2xl p-6 shadow-[5px_5px_0px_0px_#000] space-y-3">
            <h4 className="text-sm font-black uppercase text-black flex items-center space-x-2">
              <AlertTriangle className="w-4 h-4 text-black stroke-[2.5]" />
              <span>Growth Areas</span>
            </h4>
            <ul className="space-y-2 text-xs font-bold text-slate-800">
              {reportData.summary.weaknesses?.map((w, i) => (
                <li key={i} className="flex items-start space-x-2">
                  <span className="font-black text-black">⚠</span>
                  <span>{w}</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="bg-[#E0E7FF] border-[3px] border-black rounded-2xl p-6 shadow-[5px_5px_0px_0px_#000] space-y-3">
            <h4 className="text-sm font-black uppercase text-black flex items-center space-x-2">
              <Sparkles className="w-4 h-4 text-black stroke-[2.5]" />
              <span>Actionable Recommendations</span>
            </h4>
            <ul className="space-y-2 text-xs font-bold text-slate-800">
              {reportData.summary.concrete_tips?.map((t, i) => (
                <li key={i} className="flex items-start space-x-2">
                  <span className="font-black text-black">{i + 1}.</span>
                  <span>{t}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}

      {/* Bottom Actions Bar */}
      <div className="flex flex-wrap items-center justify-between gap-4 pt-4 border-t-2 border-black">
        <button
          onClick={onDeleteData}
          className="px-5 py-3 rounded-xl border-2 border-black bg-[#FF8080] hover:bg-[#ff6666] font-black text-black text-xs uppercase shadow-[3px_3px_0px_0px_#000] hover:-translate-y-0.5 active:translate-y-0.5 transition-all flex items-center space-x-2"
          title="Permanently erase recording and telemetry per retention policy"
        >
          <Trash2 className="w-4 h-4 stroke-[2.5]" />
          <span>Delete My Data & Recording</span>
        </button>

        <div className="flex flex-wrap items-center gap-3">
          <button
            onClick={onRetryDifferentQuestions}
            className="px-6 py-3 rounded-xl bg-[#67E8F9] hover:bg-[#52d6e7] border-2 border-black font-black text-black text-xs uppercase shadow-[3px_3px_0px_0px_#000] hover:-translate-y-0.5 active:translate-y-0.5 transition-all flex items-center space-x-2"
            title="Practice again with different questions rotated from the pool"
          >
            <Shuffle className="w-4 h-4 stroke-[2.5]" />
            <span>Retry with Different Questions</span>
          </button>

          <button
            type="button"
            disabled={downloadingPdf}
            onClick={handleDownloadPdf}
            className="px-6 py-3 rounded-xl bg-white hover:bg-slate-100 border-2 border-black font-black text-black text-xs uppercase shadow-[3px_3px_0px_0px_#000] hover:-translate-y-0.5 active:translate-y-0.5 transition-all flex items-center space-x-2"
          >
            <Download className="w-4 h-4 stroke-[2.5]" />
            <span>{downloadingPdf ? 'Generating PDF...' : 'Download Official PDF'}</span>
          </button>

          <button
            onClick={onResetSession}
            className="px-6 py-3 rounded-xl bg-[#FFE600] hover:bg-[#ffdf00] border-2 border-black font-black text-black text-xs uppercase shadow-[4px_4px_0px_0px_#000] hover:-translate-y-0.5 active:translate-y-0.5 transition-all flex items-center space-x-2"
          >
            <RotateCcw className="w-4 h-4 stroke-[2.5]" />
            <span>New Role Session</span>
          </button>
        </div>
      </div>
    </div>
  )
}

