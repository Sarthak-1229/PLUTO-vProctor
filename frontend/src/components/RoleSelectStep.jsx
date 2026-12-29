import React, { useEffect, useState } from 'react'
import {
  Briefcase,
  UploadCloud,
  FileText,
  Search,
  CheckCircle2,
  Sparkles,
  ArrowRight,
  User,
  AlertTriangle,
  BarChart3,
  Clock,
} from 'lucide-react'
import { MarketSource } from './MarketSource'
import { RoleDetailModal } from './RoleDetailModal'
import { formatOpenPostingsLabel } from '../utils/marketFormat'
import { authFetch } from '../utils/authClient'

const INDIA_CITIES = ['', 'Bengaluru', 'Hyderabad', 'Pune', 'Mumbai', 'Delhi-NCR', 'Chennai', 'Kolkata', 'Ahmedabad']
const LEVELS = [
  { value: '', label: 'All Levels' },
  { value: 'fresher', label: 'Fresher' },
  { value: 'mid', label: 'Mid-Level' },
  { value: 'senior', label: 'Senior' },
]

export function RoleSelectStep({
  selectedJob,
  onSelectJob,
  resumeFile,
  onResumeChange,
  savedResume = null,
  candidateName,
  onCandidateNameChange,
  onSubmitScreening,
  onSubmitWithSavedResume,
  loading,
  error = '',
  currentUser = null,
  onNavigate,
}) {
  const [searchQuery, setSearchQuery] = useState('')
  const [cityFilter, setCityFilter] = useState('')
  const [levelFilter, setLevelFilter] = useState('')
  const [sortBy, setSortBy] = useState('match')
  const [matchMap, setMatchMap] = useState({})
  const [showReplaceUpload, setShowReplaceUpload] = useState(false)
  const [marketMeta, setMarketMeta] = useState({ data_as_of: null, sources: [], sources_enabled: false, market_data_available: false, is_stale: false, loaded: false })
  const [marketRoles, setMarketRoles] = useState([])
  const [detailRoleId, setDetailRoleId] = useState(null)
  const [isDragging, setIsDragging] = useState(false)

  // Load resume-based role suitability scores for signed-in users
  useEffect(() => {
    if (!currentUser) return undefined
    let active = true
    authFetch('/api/jobs/recommendations?limit=25')
      .then((res) => (res.ok ? res.json() : null))
      .then((body) => {
        if (!active || !Array.isArray(body?.recommendations)) return
        const next = {}
        for (const rec of body.recommendations) {
          if (rec?.target_id) next[rec.target_id] = rec
        }
        setMatchMap(next)
      })
      .catch(() => {})
    return () => { active = false }
  }, [currentUser, savedResume?.id])

  useEffect(() => {
    let active = true
    setMarketRoles([])
    setMarketMeta({ loaded: false, sources: [] })
    const params = new URLSearchParams()
    if (cityFilter) params.set('city', cityFilter)
    if (levelFilter) params.set('level', levelFilter)
    const url = `/api/market/roles${params.toString() ? `?${params.toString()}` : ''}`
    fetch(url)
      .then((res) => {
        if (!res.ok) throw new Error()
        return res.json()
      })
      .then((data) => {
        if (!active) return
        if (!Array.isArray(data?.roles)) throw new Error()
        setMarketRoles(data.roles.map((r) => ({
          ...r,
          title: r.display_name || r.title,
          company: cityFilter || 'India / Global Market',
          required_skills: r.skills_required || r.required_skills || [],
          preferred_skills: r.skills_preferred || r.preferred_skills || [],
          pass_threshold: 0.65,
          is_role_family: true,
        })))
        setMarketMeta({
          data_as_of: data.data_as_of || null,
          sources: Array.isArray(data.sources) ? data.sources : [],
          sources_enabled: Boolean(data.sources_enabled),
          market_data_available: Boolean(data.market_data_available),
          is_stale: Boolean(data.is_stale),
          loaded: true,
        })
      })
      .catch(() => {
        if (active) setMarketMeta({ error: true, loaded: false, sources: [] })
      })
    return () => { active = false }
  }, [cityFilter, levelFilter])

  const activeJobs = marketRoles

  const filteredJobs = activeJobs
    .filter((job) => {
      if (!job) return false
      const q = searchQuery.toLowerCase().trim()
      if (!q) return true
      const titleMatch = (job.title || '').toLowerCase().includes(q)
      const aliasMatch = Array.isArray(job.aliases) && job.aliases.some((a) => String(a).toLowerCase().includes(q))
      const domainMatch = Array.isArray(job.question_domains) && job.question_domains.some((d) => String(d).toLowerCase().includes(q))
      const skillMatch = Array.isArray(job.required_skills) && job.required_skills.some((s) => String(s).toLowerCase().includes(q))
      return titleMatch || aliasMatch || domainMatch || skillMatch
    })
    .slice()
    .sort((a, b) => {
      if (sortBy === 'postings') return (b.open_postings || 0) - (a.open_postings || 0)
      if (sortBy === 'title') return (a.title || '').localeCompare(b.title || '')
      const ma = matchMap[a.id]?.match_score ?? -1
      const mb = matchMap[b.id]?.match_score ?? -1
      if (mb !== ma) return mb - ma
      return (b.open_postings || 0) - (a.open_postings || 0)
    })

  // Auto-select first interview-supported role if none selected
  useEffect(() => {
    if (!activeJobs.length || activeJobs.some((role) => role.id === selectedJob?.id)) return
    onSelectJob(activeJobs.find((role) => role.interview_supported) || null)
  }, [selectedJob, activeJobs, onSelectJob])

  const selectedUnsupported = !activeJobs.some((role) => role.id === selectedJob?.id && role.interview_supported)

  const handleDragOver = (e) => {
    e.preventDefault()
    setIsDragging(true)
  }

  const handleDragLeave = (e) => {
    e.preventDefault()
    setIsDragging(false)
  }

  const handleDrop = (e) => {
    e.preventDefault()
    setIsDragging(false)
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      onResumeChange(e.dataTransfer.files[0])
    }
  }

  return (
    <div className="space-y-8">
      {/* Hero Banner */}
      <div className="bg-[#FFE600] border-[3px] border-black rounded-3xl p-6 sm:p-8 shadow-[6px_6px_0px_0px_#000] space-y-3">
        <div className="inline-flex items-center space-x-1.5 px-3 py-1 bg-white border-2 border-black rounded-lg text-xs font-black uppercase shadow-[2px_2px_0px_0px_#000]">
          <Sparkles className="w-4 h-4 text-black stroke-[2.5]" />
          <span>Real Market Role Families</span>
        </div>
        <h1 className="text-3xl sm:text-4xl font-black text-black tracking-tight uppercase">
          Step 1: Choose Role &amp; Upload Resume
        </h1>
        <p className="text-sm font-bold text-black/80 max-w-2xl">
          {savedResume
            ? 'Pick a role family matched to your saved resume and launch your mock interview instantly — no re-upload needed.'
            : 'Pick a real IT role family backed by verified dataset questions and counts from stored job postings. Upload your resume to evaluate profile fit and launch a tailored mock interview.'}
        </p>
      </div>

      {/* Freshness / Unavailable / Stale Notice */}
      {marketMeta.loaded && (!marketMeta.market_data_available || marketMeta.is_stale || !marketMeta.data_as_of) && (
        <div
          role="status"
          data-testid="market-unavailable-banner"
          className="p-3 bg-[#FEF9C3] border-2 border-black rounded-xl text-xs font-bold flex items-center gap-2 shadow-[2px_2px_0px_0px_#000]"
        >
          <Clock className="w-4 h-4 shrink-0" />
          <span>
            {!marketMeta.market_data_available
              ? 'Market data unavailable — live job sources are currently disabled or have not run yet. Showing verified role families and dataset coverage.'
              : marketMeta.data_as_of
              ? `Market data last updated ${new Date(marketMeta.data_as_of).toLocaleString()} (stale).`
              : 'Live market ingestion has not run yet — showing verified role families and dataset coverage.'}
          </span>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-8">
        {/* Left Column: Real Role Families (7 Cols) */}
        <div className="lg:col-span-7 bg-white border-[3px] border-black rounded-2xl p-6 shadow-[5px_5px_0px_0px_#000] space-y-4">
          <div className="flex flex-col gap-3 border-b-2 border-black pb-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <div className="flex items-center space-x-2">
                <Briefcase className="w-5 h-5 text-black stroke-[2.5]" />
                <h2 className="text-lg font-black text-black uppercase">
                  Role Families ({filteredJobs.length}{filteredJobs.length !== activeJobs.length ? ` of ${activeJobs.length}` : ''})
                </h2>
              </div>
              <div className="relative">
                <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-slate-500 stroke-[2.5]" />
                <input
                  type="text"
                  placeholder="Search roles, aliases, skills..."
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="pl-9 pr-3 py-1.5 bg-[#F4F0EA] border-2 border-black rounded-lg text-xs font-bold text-black placeholder:text-slate-500 focus:outline-none focus:ring-2 focus:ring-[#FFE600] w-full sm:w-60"
                />
              </div>
            </div>
            {/* City & Level Filters */}
            <div className="flex flex-wrap gap-2">
              <select
                aria-label="Filter by city"
                value={cityFilter}
                onChange={(e) => setCityFilter(e.target.value)}
                className="px-2.5 py-1 bg-[#F4F0EA] border-2 border-black rounded-lg text-[11px] font-bold"
              >
                <option value="">All India / Global</option>
                {INDIA_CITIES.filter(Boolean).map((c) => (
                  <option key={c} value={c}>{c}</option>
                ))}
              </select>
              <select
                aria-label="Filter by experience level"
                value={levelFilter}
                onChange={(e) => setLevelFilter(e.target.value)}
                className="px-2.5 py-1 bg-[#F4F0EA] border-2 border-black rounded-lg text-[11px] font-bold"
              >
                {LEVELS.map((lv) => (
                  <option key={lv.value} value={lv.value}>{lv.label}</option>
                ))}
              </select>
              <select
                aria-label="Sort role families"
                value={sortBy}
                onChange={(e) => setSortBy(e.target.value)}
                className="px-2.5 py-1 bg-[#FFE600] border-2 border-black rounded-lg text-[11px] font-black uppercase"
              >
                <option value="match">Sort: Best Match</option>
                <option value="postings">Sort: Open Postings</option>
                <option value="title">Sort: A–Z</option>
              </select>
            </div>
          </div>

          {/* Role List (enlarged scroll container) */}
          <div className="space-y-3 max-h-[680px] overflow-y-auto pr-1">
            {filteredJobs.length === 0 ? (
              <div className="text-center py-10 font-bold text-xs uppercase text-slate-500 bg-[#F4F0EA] rounded-xl border-2 border-dashed border-black">
                {marketMeta.error ? 'Could not load roles. Please retry in a moment.'
                  : !marketMeta.loaded ? 'Loading roles…' : 'No roles match your search and filters.'}
              </div>
            ) : (
              filteredJobs.map((job) => {
                const isSelected = selectedJob?.id === job.id
                const supported = job.interview_supported !== false
                const rec = matchMap[job.id]
                const score = typeof rec?.match_score === 'number' ? Math.round(rec.match_score) : null
                return (
                  <div
                    key={job.id}
                    onClick={() => onSelectJob(job)}
                    className={`p-4 rounded-xl border-2 border-black cursor-pointer transition-all ${
                      isSelected
                        ? 'bg-[#FEF9C3] shadow-[4px_4px_0px_0px_#000] -translate-y-0.5'
                        : 'bg-[#F4F0EA] hover:bg-white shadow-[2px_2px_0px_0px_#000] hover:-translate-y-0.5'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <h3 className="font-black text-sm text-black flex items-center space-x-1.5">
                          <span>{job.title}</span>
                          {isSelected && <CheckCircle2 className="w-4 h-4 text-black stroke-[3]" />}
                        </h3>
                        <p className="text-[11px] font-bold text-slate-600 mt-0.5">
                          {marketMeta.market_data_available
                            ? formatOpenPostingsLabel(job.open_postings, cityFilter || 'India / Global')
                            : 'Market data unavailable'}
                          {typeof job.coverage_questions === 'number' && (
                            <> • {job.coverage_questions} dataset Qs</>
                          )}
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        {score !== null && (
                          <span
                            className={`px-2 py-0.5 rounded border border-black text-[10px] font-mono font-black ${
                              score >= 60 ? 'bg-[#DCFCE7] text-emerald-950' : score >= 35 ? 'bg-[#FFE600] text-black' : 'bg-white text-slate-700'
                            }`}
                          >
                            {score}% Fit
                          </span>
                        )}
                        {!supported ? (
                          <span className="px-2 py-0.5 rounded bg-slate-200 border border-black text-[10px] font-black uppercase">
                            Coming Soon
                          </span>
                        ) : (
                          <span className="px-2 py-0.5 rounded bg-black text-[#FFE600] text-[10px] font-mono font-black">
                            Ready
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 mt-3">
                      <div className="flex flex-wrap gap-1.5">
                        {job.required_skills?.slice(0, 4).map((skill) => (
                          <span
                            key={skill}
                            className="px-2 py-0.5 bg-white border border-black rounded text-[10px] font-black uppercase text-black"
                          >
                            {skill}
                          </span>
                        ))}
                      </div>
                      {job.is_role_family && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation()
                            setDetailRoleId(job.id)
                          }}
                          className="px-2 py-0.5 bg-white hover:bg-[#FFE600] border border-black rounded text-[10px] font-black uppercase inline-flex items-center gap-1"
                        >
                          <BarChart3 className="w-3 h-3" /> Market Info
                        </button>
                      )}
                    </div>
                  </div>
                )
              })
            )}
          </div>

          {/* Required Source Attribution Footer */}
          <div className="text-[10px] font-bold text-slate-600 border-t-2 border-black/10 pt-2 flex flex-wrap justify-between gap-1">
            <span>
              {marketMeta.sources.map((source, index) => (
                <React.Fragment key={source}>
                  {index ? ', ' : 'Sources · '}<MarketSource source={source} statistics />
                </React.Fragment>
              ))}
            </span>
            <span>
              {marketMeta.data_as_of
                ? `Updated ${new Date(marketMeta.data_as_of).toLocaleString()}`
                : 'Counts reflect DB-indexed active postings only'}
            </span>
          </div>
        </div>

        {/* Right Column: Candidate Info & Resume Upload (5 Cols) */}
        <div className="lg:col-span-5 bg-white border-[3px] border-black rounded-2xl p-6 shadow-[5px_5px_0px_0px_#000] flex flex-col justify-between space-y-6">
          <div className="space-y-4">
            <div className="flex items-center space-x-2 border-b-2 border-black pb-3">
              <UploadCloud className="w-5 h-5 text-black stroke-[2.5]" />
              <h2 className="text-lg font-black text-black uppercase">Candidate Profile</h2>
            </div>

            <div className="space-y-1.5">
              <label className="text-xs font-black uppercase text-slate-700 flex items-center space-x-1">
                <User className="w-3.5 h-3.5 stroke-[2.5]" />
                <span>Full Name</span>
              </label>
              <input
                type="text"
                value={candidateName}
                onChange={(e) => onCandidateNameChange(e.target.value)}
                placeholder="e.g. Alex Morgan"
                className="w-full p-2.5 bg-[#F4F0EA] border-2 border-black rounded-lg text-xs font-bold text-black placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-[#FFE600]"
              />
            </div>

            <div className="space-y-1.5">
              <label className="text-xs font-black uppercase text-slate-700">Resume Document</label>
              {savedResume && !resumeFile && !showReplaceUpload ? (
                <div
                  data-testid="saved-resume-card"
                  className="p-4 bg-[#DCFCE7] border-2 border-black rounded-xl shadow-[3px_3px_0px_0px_#000] space-y-2.5"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-start gap-2 min-w-0">
                      <CheckCircle2 className="w-5 h-5 text-emerald-800 shrink-0 mt-0.5 stroke-[2.5]" />
                      <div className="min-w-0">
                        <p className="text-[11px] font-black uppercase text-emerald-950">Using Your Saved Resume</p>
                        <p className="text-xs font-black text-black break-all mt-0.5">{savedResume.original_filename}</p>
                        <p className="text-[10px] font-bold text-emerald-900 mt-0.5">
                          {savedResume.skills_count || 0} skills parsed
                          {savedResume.file_size_bytes ? ` • ${Math.max(1, Math.round(savedResume.file_size_bytes / 1024))} KB` : ''}
                        </p>
                      </div>
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={() => setShowReplaceUpload(true)}
                      className="px-2.5 py-1 bg-white hover:bg-[#FFE600] border-2 border-black rounded-lg text-[10px] font-black uppercase"
                    >
                      Use Different File
                    </button>
                    {onNavigate && (
                      <button
                        type="button"
                        onClick={() => onNavigate('/profile')}
                        className="px-2.5 py-1 bg-white hover:bg-[#67E8F9] border-2 border-black rounded-lg text-[10px] font-black uppercase"
                      >
                        Edit Profile
                      </button>
                    )}
                  </div>
                </div>
              ) : (
                <div
                  onDragOver={handleDragOver}
                  onDragLeave={handleDragLeave}
                  onDrop={handleDrop}
                  className={`border-2 border-dashed border-black rounded-xl p-6 text-center cursor-pointer transition-colors ${
                    isDragging
                      ? 'bg-[#FEF9C3]'
                      : resumeFile
                      ? 'bg-[#DCFCE7]'
                      : 'bg-[#F4F0EA] hover:bg-slate-50'
                  }`}
                  onClick={() => document.getElementById('resume-file-input').click()}
                >
                  <input
                    id="resume-file-input"
                    type="file"
                    accept=".pdf,.docx,.txt"
                    className="hidden"
                    onChange={(e) => {
                      if (e.target.files?.[0]) onResumeChange(e.target.files[0])
                    }}
                  />
                  <FileText className="w-10 h-10 mx-auto text-black stroke-[2] mb-2" />
                  {resumeFile ? (
                    <div className="space-y-1">
                      <p className="text-xs font-black text-black break-all">{resumeFile.name}</p>
                      <p className="text-[10px] font-bold text-slate-600">
                        {(resumeFile.size / 1024).toFixed(1)} KB • Click to replace
                      </p>
                    </div>
                  ) : (
                    <div className="space-y-1">
                      <p className="text-xs font-black text-black uppercase">
                        Drop your resume here, or <span className="underline">browse</span>
                      </p>
                      <p className="text-[10px] font-bold text-slate-500">Supports PDF, DOCX, TXT up to 10 MB</p>
                    </div>
                  )}
                  {savedResume && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation()
                        onResumeChange(null)
                        setShowReplaceUpload(false)
                      }}
                      className="mt-2 px-2.5 py-1 bg-white border border-black rounded text-[10px] font-black uppercase"
                    >
                      Back to Saved Resume
                    </button>
                  )}
                </div>
              )}
            </div>

            {selectedJob && (
              <div className="p-3 bg-[#F4F0EA] border-2 border-black rounded-xl text-xs space-y-1">
                <span className="font-black text-black uppercase text-[11px]">Selected Role:</span>
                <p className="font-bold text-black">{selectedJob.title}</p>
                {selectedUnsupported && (
                  <p className="text-[11px] font-bold text-amber-900">
                    Mock interview coming soon — we are expanding dataset coverage for this role.
                  </p>
                )}
              </div>
            )}
          </div>

          {error && (
            <div role="alert" className="p-3 bg-[#FEE2E2] border-2 border-black rounded-xl text-xs font-bold text-red-950 flex items-start space-x-2 shadow-[2px_2px_0px_0px_#000]">
              <AlertTriangle className="w-4 h-4 text-red-700 shrink-0 mt-0.5 stroke-[2.5]" />
              <span>{error}</span>
            </div>
          )}

          <button
            disabled={!selectedJob || selectedUnsupported || (!resumeFile && !savedResume) || loading}
            onClick={() => {
              if (!resumeFile && savedResume && onSubmitWithSavedResume) {
                onSubmitWithSavedResume(savedResume.id, selectedJob.id)
              } else {
                onSubmitScreening()
              }
            }}
            className="w-full py-3.5 rounded-xl bg-[#FFE600] hover:bg-[#ffdf00] border-[3px] border-black font-black text-black text-xs uppercase shadow-[4px_4px_0px_0px_#000] hover:-translate-y-0.5 active:translate-y-0.5 active:shadow-[1px_1px_0px_0px_#000] disabled:opacity-50 disabled:cursor-not-allowed transition-all flex items-center justify-center space-x-2"
          >
            {loading ? (
              <span>Analyzing Profile &amp; Skills...</span>
            ) : selectedUnsupported ? (
              <span>Mock Interview Coming Soon</span>
            ) : (
              <>
                <span>{savedResume && !resumeFile ? 'Start Screening with Saved Resume' : 'Run Resume Screening Fit'}</span>
                <ArrowRight className="w-4 h-4 stroke-[2.5]" />
              </>
            )}
          </button>
        </div>
      </div>

      {detailRoleId && (
        <RoleDetailModal
          roleFamilyId={detailRoleId}
          city={cityFilter}
          level={levelFilter}
          onClose={() => setDetailRoleId(null)}
          onTakeInterview={(detail) => {
            onSelectJob({
              ...detail,
              title: detail.display_name,
              company: cityFilter || 'India / Global Market',
              required_skills: detail.skills_required || [],
              preferred_skills: detail.skills_preferred || [],
              pass_threshold: 0.65,
              is_role_family: true,
            })
            setDetailRoleId(null)
          }}
        />
      )}
    </div>
  )
}
