import { MarketSource } from './MarketSource'
import React, { useEffect, useState } from 'react'
import {
  Compass,
  Sparkles,
  ArrowRight,
  RefreshCw,
  ExternalLink,
  Globe,
  Search,
  MapPin,
  Briefcase,
} from 'lucide-react'
import { authFetch } from '../utils/authClient'

export function RecommendationsPage({ onSelectJobForInterview, onNavigate }) {
  const [activeTab, setActiveTab] = useState('matched') // 'matched' | 'live'
  const [data, setData] = useState(null)
  const [liveData, setLiveData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [loadingLive, setLoadingLive] = useState(false)
  const [error, setError] = useState('')
  const [liveQuery, setLiveQuery] = useState('')
  const [liveSource, setLiveSource] = useState('all')
  const [liveWorkMode, setLiveWorkMode] = useState('all')
  const [liveLevel, setLiveLevel] = useState('all')
  const [liveLocation, setLiveLocation] = useState('')
  const [liveHasSalary, setLiveHasSalary] = useState(false)
  const [liveSort, setLiveSort] = useState('default')

  const loadRecommendations = async () => {
    setLoading(true)
    setError('')
    try {
      const res = await authFetch('/api/jobs/recommendations')
      const body = await res.json()
      if (!res.ok) throw new Error(body.detail || 'Could not compute recommendations.')
      setData(body)
    } catch (err) {
      setError(err.message || 'Recommendations error.')
    } finally {
      setLoading(false)
    }
  }

  const loadLiveJobs = async (overrides = {}) => {
    const qVal = overrides.q !== undefined ? overrides.q : liveQuery
    const srcVal = overrides.source !== undefined ? overrides.source : liveSource
    const modeVal = overrides.work_mode !== undefined ? overrides.work_mode : liveWorkMode
    const lvlVal = overrides.level !== undefined ? overrides.level : liveLevel
    const locVal = overrides.location !== undefined ? overrides.location : liveLocation
    const salVal = overrides.has_salary !== undefined ? overrides.has_salary : liveHasSalary
    const sortVal = overrides.sort !== undefined ? overrides.sort : liveSort
    setLoadingLive(true)
    setError('')
    try {
      const params = new URLSearchParams()
      if (qVal.trim()) params.set('q', qVal.trim())
      if (srcVal !== 'all') params.set('source', srcVal)
      if (modeVal !== 'all') params.set('work_mode', modeVal)
      if (lvlVal !== 'all') params.set('level', lvlVal)
      if (locVal.trim()) params.set('location', locVal.trim())
      if (salVal) params.set('has_salary', 'true')
      if (sortVal && sortVal !== 'default') params.set('sort', sortVal)
      const res = await authFetch(`/api/jobs/live?${params.toString()}`)
      const body = await res.json()
      if (!res.ok) throw new Error(body.detail || 'Could not load postings.')
      setLiveData(body)
    } catch (err) {
      setError(err.message || 'Could not load postings.')
    } finally {
      setLoadingLive(false)
    }
  }

  useEffect(() => {
    loadRecommendations()
    loadLiveJobs()
  }, [])

  return (
    <div className="max-w-6xl mx-auto space-y-6">
      <div className="bg-white border-[3px] border-black rounded-3xl p-6 sm:p-8 shadow-[6px_6px_0px_0px_#000] space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-4 border-b-2 border-black pb-4">
          <div>
            <h1 className="text-2xl font-black uppercase text-black flex items-center space-x-2">
              <Compass className="w-6 h-6 stroke-[2.5]" />
              <span>Job Roles & Live Open Positions</span>
            </h1>
            <p className="text-xs font-bold text-slate-600">
              Explore roles matched to your profile and recent postings from stored job feeds.
            </p>
          </div>
          <div className="flex items-center space-x-2">
            <button
              type="button"
              onClick={() => onNavigate('/profile')}
              className="px-3 py-2 rounded-xl bg-[#F4F0EA] border-2 border-black text-xs font-black uppercase hover:bg-[#FFE600]"
            >
              Update Profile / Resume
            </button>
            <button
              type="button"
              onClick={() => (activeTab === 'matched' ? loadRecommendations() : loadLiveJobs())}
              className="px-3 py-2 rounded-xl bg-[#FFE600] border-2 border-black text-xs font-black uppercase flex items-center space-x-1 shadow-[2px_2px_0px_0px_#000]"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${(loading || loadingLive) ? 'animate-spin' : ''}`} />
              <span>{activeTab === 'live' ? 'Reload postings' : 'Refresh'}</span>
            </button>
          </div>
        </div>

        {/* Tabs */}
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => setActiveTab('matched')}
            className={`px-4 py-2 rounded-xl border-2 border-black text-xs font-black uppercase flex items-center space-x-1.5 shadow-[2px_2px_0px_0px_#000] ${
              activeTab === 'matched' ? 'bg-[#FFE600]' : 'bg-[#F4F0EA] hover:bg-yellow-50'
            }`}
          >
            <Sparkles className="w-3.5 h-3.5" />
            <span>Matched Mock Roles ({data?.recommendations?.length || 0})</span>
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('live')}
            className={`px-4 py-2 rounded-xl border-2 border-black text-xs font-black uppercase flex items-center space-x-1.5 shadow-[2px_2px_0px_0px_#000] ${
              activeTab === 'live' ? 'bg-[#67E8F9]' : 'bg-[#F4F0EA] hover:bg-cyan-50'
            }`}
          >
            <Globe className="w-3.5 h-3.5" />
            <span>Job postings{liveData ? ' (' + liveData.jobs.length + ')' : ''}</span>
          </button>
        </div>

        {error && <div className="p-3 bg-[#FEE2E2] border-2 border-black rounded-xl text-xs font-bold">{error}</div>}

        {/* TAB 1: Personalized Role Recommendations */}
        {activeTab === 'matched' && (
          <>
            {loading && <div className="p-6 text-xs font-black uppercase">Computing role matches...</div>}
            {data && (
              <>
                <div className="flex flex-wrap items-center gap-2 text-xs font-black uppercase">
                  <span className="px-3 py-1 rounded-lg bg-[#67E8F9] border-2 border-black">
                    Signal Source: {data.source_type}
                  </span>
                  <span className="px-3 py-1 rounded-lg bg-[#DCFCE7] border-2 border-black">
                    Skills Detected: {data.candidate_skills?.length || 0}
                  </span>
                  {!data.has_completed_interview && (
                    <span className="px-3 py-1 rounded-lg bg-[#FEF08A] border-2 border-black flex items-center space-x-1">
                      <Sparkles className="w-3.5 h-3.5" />
                      <span>Ready Before Your First Interview</span>
                    </span>
                  )}
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {(data.recommendations || []).map((rec) => (
                    <div
                      key={`${rec.target_type}_${rec.target_id}`}
                      className="p-5 rounded-2xl border-2 border-black bg-[#F4F0EA] shadow-[4px_4px_0px_0px_#000] flex flex-col justify-between space-y-4"
                    >
                      <div className="space-y-2">
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <span className="text-[10px] font-black uppercase px-2 py-0.5 rounded bg-white border border-black">
                              {rec.company} • {rec.level}
                            </span>
                            <h3 className="font-black text-lg text-black mt-1">{rec.title}</h3>
                          </div>
                          <span className="px-2.5 py-1 rounded-xl bg-[#FFE600] border-2 border-black font-mono font-black text-sm">
                            {rec.match_score}%
                          </span>
                        </div>
                        <p className="text-xs font-bold text-slate-700">{rec.why_recommended}</p>
                        {rec.matched_skills?.length > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {rec.matched_skills.map((s) => (
                              <span key={s} className="px-2 py-0.5 rounded bg-[#DCFCE7] border border-black text-[10px] font-black uppercase">
                                ✓ {s}
                              </span>
                            ))}
                          </div>
                        )}
                        {rec.missing_skills?.length > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {rec.missing_skills.slice(0, 3).map((s) => (
                              <span key={s} className="px-2 py-0.5 rounded bg-white border border-black text-[10px] font-bold text-slate-600">
                                + {s}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>

                      {rec.interview_job_id && onSelectJobForInterview && (
                        <button
                          type="button"
                          onClick={() => onSelectJobForInterview(rec.interview_job_id)}
                          className="w-full py-2.5 rounded-xl bg-white hover:bg-[#FFE600] border-2 border-black font-black text-xs uppercase flex items-center justify-center space-x-1 shadow-[2px_2px_0px_0px_#000]"
                        >
                          <span>Practice Mock Interview</span>
                          <ArrowRight className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              </>
            )}
          </>
        )}

        {/* TAB 2: Live Open-Source Platform Jobs */}
        {activeTab === 'live' && (
          <div className="space-y-5">
            {/* Search, Filters & Sort */}
            <div className="p-3 bg-[#F4F0EA] border-2 border-black rounded-2xl flex flex-wrap items-center gap-2">
              <div className="relative flex-1 min-w-[200px]">
                <Search className="w-3.5 h-3.5 absolute left-3 top-2.5 text-slate-500" />
                <input
                  type="text"
                  value={liveQuery}
                  onChange={(e) => setLiveQuery(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && loadLiveJobs()}
                  placeholder="Search title, company, Python, SQL..."
                  className="w-full pl-8 pr-3 py-1.5 bg-white border-2 border-black rounded-xl text-xs font-bold outline-none"
                />
              </div>
              <input
                type="text"
                value={liveLocation}
                onChange={(e) => setLiveLocation(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && loadLiveJobs()}
                placeholder="City / Country"
                className="w-32 px-2.5 py-1.5 bg-white border-2 border-black rounded-xl text-xs font-bold outline-none"
              />
              <select
                value={liveSource}
                onChange={(e) => { setLiveSource(e.target.value); loadLiveJobs({ source: e.target.value }) }}
                aria-label="Filter by source"
                className="px-3 py-1.5 bg-white border-2 border-black rounded-xl text-xs font-black uppercase outline-none"
              >
                <option value="all">All sources</option>
                <option value="adzuna">Adzuna</option>
                <option value="jooble">Jooble</option>
                <option value="arbeitnow">Arbeitnow</option>
                <option value="remotive">Remotive</option>
                <option value="jobicy">Jobicy</option>
                <option value="themuse">The Muse</option>
              </select>
              <select
                value={liveWorkMode}
                onChange={(e) => { setLiveWorkMode(e.target.value); loadLiveJobs({ work_mode: e.target.value }) }}
                aria-label="Filter by work mode"
                className="px-3 py-1.5 bg-white border-2 border-black rounded-xl text-xs font-black uppercase outline-none"
              >
                <option value="all">Any Mode</option>
                <option value="Remote">Remote</option>
                <option value="Hybrid">Hybrid</option>
                <option value="Onsite">Onsite</option>
              </select>
              <select
                value={liveLevel}
                onChange={(e) => { setLiveLevel(e.target.value); loadLiveJobs({ level: e.target.value }) }}
                aria-label="Filter by experience level"
                className="px-3 py-1.5 bg-white border-2 border-black rounded-xl text-xs font-black uppercase outline-none"
              >
                <option value="all">Any Level</option>
                <option value="Intern">Intern</option>
                <option value="Entry">Entry / Junior</option>
                <option value="Mid">Mid</option>
                <option value="Senior">Senior</option>
              </select>
              <select
                value={liveSort}
                onChange={(e) => { setLiveSort(e.target.value); loadLiveJobs({ sort: e.target.value }) }}
                aria-label="Sort job postings"
                className="px-3 py-1.5 bg-[#FFE600] border-2 border-black rounded-xl text-xs font-black uppercase outline-none"
              >
                <option value="default">Sort: Best Match</option>
                <option value="newest">Sort: Newest</option>
                <option value="salary_desc">Sort: Highest Salary</option>
                <option value="salary_asc">Sort: Lowest Salary</option>
                <option value="company">Sort: Company A–Z</option>
                <option value="title">Sort: Title A–Z</option>
              </select>
              <label className="inline-flex items-center gap-1.5 px-2 text-xs font-black uppercase cursor-pointer">
                <input
                  type="checkbox"
                  checked={liveHasSalary}
                  onChange={(e) => { setLiveHasSalary(e.target.checked); loadLiveJobs({ has_salary: e.target.checked }) }}
                  className="accent-black"
                />
                <span>Salary only</span>
              </label>
              <button
                type="button"
                onClick={() => loadLiveJobs()}
                className="px-3.5 py-1.5 bg-black text-[#FFE600] border-2 border-black rounded-xl text-xs font-black uppercase"
              >
                Filter
              </button>
              <button
                type="button"
                onClick={() => {
                  setLiveQuery(''); setLiveSource('all'); setLiveWorkMode('all')
                  setLiveLevel('all'); setLiveLocation(''); setLiveHasSalary(false); setLiveSort('default')
                  loadLiveJobs({ q: '', source: 'all', work_mode: 'all', level: 'all', location: '', has_salary: false, sort: 'default' })
                }}
                className="px-2.5 py-1.5 bg-white border-2 border-black rounded-xl text-[11px] font-black uppercase hover:bg-[#FECDD3]"
              >
                Clear
              </button>
            </div>

            {/* Direct India / Major Platform Search Links (Naukri, LinkedIn, Internshala, Wellfound) */}
            {liveData?.external_search_links?.length > 0 && (
              <div className="p-4 bg-[#FEF9C3] border-2 border-black rounded-2xl space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-black uppercase text-black">
                    Direct Search on Major Job Portals (India & Global)
                  </span>
                  <span className="text-[10px] font-bold text-slate-700">
                    Tailored to your profile skills
                  </span>
                </div>
                <div className="flex flex-wrap gap-2">
                  {liveData.external_search_links.map((lk) => (
                    <a
                      key={lk.platform}
                      href={lk.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="px-3 py-1.5 bg-white hover:bg-[#FFE600] border-2 border-black rounded-xl text-xs font-black uppercase flex items-center space-x-1.5 shadow-[2px_2px_0px_0px_#000]"
                    >
                      <span>{lk.platform}</span>
                      <span className="text-[10px] font-bold text-slate-500">({lk.region})</span>
                      <ExternalLink className="w-3 h-3" />
                    </a>
                  ))}
                </div>
              </div>
            )}

            {liveData && !loadingLive && (
              <p className="text-xs font-bold" role="status">
                {liveData.last_refreshed_at
                  ? 'Last updated ' + new Date(liveData.last_refreshed_at).toLocaleString()
                  : 'No successful import yet.'}
                {liveData.is_stale && liveData.last_refreshed_at && ' · Postings may be out of date.'}
              </p>
            )}
            {loadingLive && <div className="p-6 text-xs font-black uppercase">Loading stored postings…</div>}

            {!loadingLive && liveData && (liveData.jobs || []).length === 0 && (
              <div className="p-8 border-2 border-dashed border-black rounded-2xl text-center text-xs font-bold text-slate-600">
                No stored postings match these filters.
              </div>
            )}

            {!loadingLive && liveData && (liveData.jobs || []).length > 0 && (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {liveData.jobs.map((job) => (
                  <div
                    key={job.id}
                    className="p-5 rounded-2xl border-2 border-black bg-[#F4F0EA] shadow-[4px_4px_0px_0px_#000] flex flex-col justify-between space-y-3"
                  >
                    <div className="space-y-2">
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="text-[10px] font-black uppercase px-2 py-0.5 rounded bg-black text-[#FFE600]">
                              <MarketSource source={job.source} />
                            </span>
                            <span className="text-[10px] font-black uppercase px-2 py-0.5 rounded bg-white border border-black">
                              {job.work_mode}
                            </span>
                            {job.level && (
                              <span className="text-[10px] font-bold px-2 py-0.5 rounded bg-[#E0E7FF] border border-black">
                                {job.level}
                              </span>
                            )}
                          </div>
                          <h3 className="font-black text-base text-black mt-1.5 leading-snug">{job.title}</h3>
                          <p className="text-xs font-bold text-slate-700 flex flex-wrap items-center gap-2 mt-0.5">
                            <span className="inline-flex items-center space-x-1"><Briefcase className="w-3 h-3" /><span>{job.company}</span></span>
                            <span className="inline-flex items-center space-x-1"><MapPin className="w-3 h-3" /><span>{job.location}</span></span>
                          </p>
                        </div>
                        {job.match_score !== null && job.match_score !== undefined && (
                          <span className="px-2 py-1 rounded-xl bg-[#FFE600] border-2 border-black font-mono font-black text-xs shrink-0">
                            {Math.round(job.match_score)}%
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-2 text-[10px] font-black uppercase">
                        <span className="px-2 py-0.5 rounded bg-[#DCFCE7] border border-black text-emerald-950">
                          {job.openings_label || 'Open'}
                        </span>
                        {job.salary_text && (
                          <span className="px-2 py-0.5 rounded bg-white border border-black">
                            {job.salary_text}
                          </span>
                        )}
                      </div>

                      {job.skills?.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {job.skills.slice(0, 6).map((s) => (
                            <span
                              key={s}
                              className={`px-1.5 py-0.5 rounded border border-black text-[10px] font-bold ${
                                job.matched_skills?.includes(s) ? 'bg-[#A7F3D0] text-emerald-950 font-black' : 'bg-white text-slate-700'
                              }`}
                            >
                              {s}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="flex flex-wrap gap-2 pt-2 border-t border-slate-300">
                      <a
                        href={job.apply_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="flex-1 py-2 px-3 rounded-xl bg-[#FFE600] hover:bg-yellow-400 border-2 border-black font-black text-[11px] uppercase flex items-center justify-center space-x-1 shadow-[2px_2px_0px_0px_#000]"
                      >
                        <span>Apply Externally</span>
                        <ExternalLink className="w-3 h-3" />
                      </a>
                      {job.interview_job_id && onSelectJobForInterview && (
                        <button
                          type="button"
                          onClick={() => onSelectJobForInterview(job.interview_job_id)}
                          className="flex-1 py-2 px-3 rounded-xl bg-white hover:bg-[#67E8F9] border-2 border-black font-black text-[11px] uppercase flex items-center justify-center space-x-1 shadow-[2px_2px_0px_0px_#000]"
                        >
                          <span>Mock Interview</span>
                          <ArrowRight className="w-3 h-3" />
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {liveData?.compliance_note && (
              <p className="text-[10px] font-bold text-slate-500 text-center pt-1">
                {liveData.compliance_note}
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
