import React from 'react'
import { RefreshCw, AlertTriangle, Clock } from 'lucide-react'

export function ProcessingStep({ processingStatus, sessionId, onRetryAnalysis }) {
  const viewState = processingStatus?.viewState || 'running'
  const isFailed = viewState === 'failed' || viewState === 'stale'
  const isWaitingCap = viewState === 'waiting_for_capacity'
  const isDelayed = viewState === 'delayed'
  const isPausedQueue = isDelayed || isWaitingCap
  const videoPct = processingStatus?.video_pct || 0
  const audioPct = processingStatus?.audio_pct || 0

  return (
    <div className="max-w-md mx-auto text-center py-16 space-y-6">
      <div
        className={`w-20 h-20 border-[3px] border-black rounded-2xl text-black mx-auto flex items-center justify-center shadow-[5px_5px_0px_0px_#000] rotate-3 ${
          isFailed ? 'bg-[#FECDD3]' : isPausedQueue ? 'bg-[#FEF08A]' : 'bg-[#FFE600]'
        }`}
      >
        {isFailed ? (
          <AlertTriangle className="w-10 h-10 stroke-[2.5]" />
        ) : isPausedQueue ? (
          <Clock className="w-10 h-10 stroke-[2.5]" />
        ) : (
          <RefreshCw className="w-10 h-10 animate-spin stroke-[2.5]" />
        )}
      </div>

      <div>
        <h2 className="text-3xl font-black text-black uppercase tracking-tight">
          {isFailed
            ? 'Analysis Needs Retry'
            : isWaitingCap
            ? 'Waiting for Scoring Capacity'
            : isDelayed
            ? 'Queued for Processing'
            : 'Analyzing Interview Performance'}
        </h2>
        <p className="text-xs sm:text-sm font-bold text-slate-600 mt-2">
          {isWaitingCap
            ? 'waiting for scoring capacity'
            : isDelayed
            ? 'queued, waiting for the processing service'
            : processingStatus?.stage || 'Running deep multimodal analysis pipelines...'}
        </p>
        {isFailed && processingStatus?.error && (
          <div className="mt-3 p-3 rounded-xl bg-[#FEE2E2] border-2 border-black text-left text-xs font-bold text-red-950 break-words">
            {processingStatus.error}
          </div>
        )}
      </div>

      {/* Progress Bars Deck */}
      <div className="p-6 rounded-2xl bg-white border-[3px] border-black text-left space-y-4 shadow-[5px_5px_0px_0px_#000]">
        <div className="space-y-1.5">
          <div className="flex justify-between text-xs font-black uppercase text-black">
            <span>Vision & Gaze (MediaPipe 478 Mesh)</span>
            <span className="font-mono">{videoPct}%</span>
          </div>
          <div className="h-4 w-full bg-[#F4F0EA] rounded-full overflow-hidden border-2 border-black">
            <div
              className="h-full bg-[#FFE600] border-r-2 border-black transition-all duration-300"
              style={{ width: `${videoPct}%` }}
            />
          </div>
        </div>

        <div className="space-y-1.5">
          <div className="flex justify-between text-xs font-black uppercase text-black">
            <span>Acoustics & Speech ASR</span>
            <span className="font-mono">{audioPct}%</span>
          </div>
          <div className="h-4 w-full bg-[#F4F0EA] rounded-full overflow-hidden border-2 border-black">
            <div
              className="h-full bg-[#67E8F9] border-r-2 border-black transition-all duration-300"
              style={{ width: `${audioPct}%` }}
            />
          </div>
        </div>

        {isDelayed && (
          <p className="text-[11px] font-bold text-amber-900 bg-[#FEF9C3] border border-black rounded-lg p-2">
            Your recording is safely saved. Analysis will begin automatically as soon as the processing worker checks in.
          </p>
        )}

        {isFailed && onRetryAnalysis && (
          <button
            type="button"
            onClick={onRetryAnalysis}
            className="w-full py-2.5 px-4 rounded-xl bg-[#FFE600] hover:bg-yellow-400 border-2 border-black font-black text-xs uppercase text-black shadow-[3px_3px_0px_0px_#000]"
          >
            Retry analysis
          </button>
        )}
      </div>

      <div className="text-xs font-mono font-bold text-slate-600">
        Session Reference: <span className="bg-white px-2.5 py-1 border border-black rounded shadow-[1px_1px_0px_0px_#000]">{sessionId}</span>
      </div>
    </div>
  )
}
