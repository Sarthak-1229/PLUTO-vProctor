import { useState, useEffect } from 'react'
import { AlertCircle, WifiOff, X } from 'lucide-react'

/**
 * Pure capability evaluator exported for unit tests (R-4 / FE-6 / FE-4).
 */
export function evaluateBrowserCapabilities(win = typeof window !== 'undefined' ? window : null, nav = typeof navigator !== 'undefined' ? navigator : null) {
  if (!win || !nav) return { blockingError: null, notices: [] }
  const isMobile = /Android|webOS|iPhone|iPad|iPod|BlackBerry|IEMobile|Opera Mini/i.test(nav.userAgent || '')
  const hasMedia = Boolean(nav.mediaDevices && nav.mediaDevices.getUserMedia)
  const hasRecorder = typeof win.MediaRecorder !== 'undefined'
  const hasSpeechRec = Boolean(win.SpeechRecognition || win.webkitSpeechRecognition)

  if (!hasMedia || !hasRecorder) {
    return {
      blockingError: 'Unsupported browser: video/audio recording APIs are missing. Please switch to desktop Google Chrome or Microsoft Edge to take an interview.',
      notices: [],
    }
  }

  const notices = []
  if (!hasSpeechRec) {
    notices.push('Live speech captions are unavailable in this browser (SpeechRecognition not supported). Your audio will still be recorded and transcribed accurately after the interview.')
  }
  if (isMobile) {
    notices.push('Mobile device detected. For optimal proctoring and camera framing, desktop Google Chrome is strongly recommended.')
  }
  return { blockingError: null, notices }
}

export function BrowserSupportBanner() {
  const [caps, setCaps] = useState({ blockingError: null, notices: [] })
  const [dismissed, setDismissed] = useState(false)
  const [isOffline, setIsOffline] = useState(
    typeof navigator !== 'undefined' ? navigator.onLine === false : false,
  )

  useEffect(() => {
    setCaps(evaluateBrowserCapabilities())
    const onOffline = () => setIsOffline(true)
    const onOnline = () => setIsOffline(false)
    window.addEventListener('offline', onOffline)
    window.addEventListener('online', onOnline)
    return () => {
      window.removeEventListener('offline', onOffline)
      window.removeEventListener('online', onOnline)
    }
  }, [])

  return (
    <>
      {isOffline && (
        <div
          role="alert"
          className="bg-[#FF4D4D] border-b-2 border-black px-4 py-2.5 flex items-center gap-2 text-xs font-black text-white shadow-[0_2px_0_0_#000]"
        >
          <WifiOff className="w-4 h-4 stroke-[2.5] shrink-0" />
          <span>You are offline. Requests will retry automatically when your connection returns.</span>
        </div>
      )}

      {caps.blockingError && (
        <div
          role="alert"
          data-testid="unsupported-browser-banner"
          className="bg-[#FECDD3] border-b-2 border-black px-4 py-3 flex items-center gap-2 text-xs font-black text-red-950 shadow-[0_2px_0_0_#000]"
        >
          <AlertCircle className="w-4 h-4 stroke-[2.5] shrink-0" />
          <span>{caps.blockingError}</span>
        </div>
      )}

      {!caps.blockingError && caps.notices.length > 0 && !dismissed && (
        <div
          role="status"
          data-testid="browser-notice-banner"
          className="bg-[#FFE600] border-b-2 border-black px-4 py-2.5 flex items-center justify-between gap-2 text-xs font-bold text-black shadow-[0_2px_0_0_#000]"
        >
          <div className="flex items-start space-x-2">
            <AlertCircle className="w-4 h-4 stroke-[2.5] shrink-0 mt-0.5" />
            <span>{caps.notices.join(' ')}</span>
          </div>
          <button
            onClick={() => setDismissed(true)}
            className="p-1 hover:bg-black/10 rounded transition-colors text-black shrink-0"
            title="Dismiss"
          >
            <X className="w-4 h-4 stroke-[2.5]" />
          </button>
        </div>
      )}
    </>
  )
}
