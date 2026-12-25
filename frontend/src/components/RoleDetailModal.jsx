import React, { useEffect, useState } from 'react'
import { X, ExternalLink, Building2, TrendingUp, MapPin, ShieldAlert, CheckCircle2 } from 'lucide-react'
import {
  buildDeepSearchLinks,
  postingsQuery,
  formatOpenPostingsLabel,
  formatSalaryRange,
  formatVacanciesLabel,
} from '../utils/marketFormat'

import { MarketSource } from './MarketSource'

export function RoleDetailModal({ roleFamilyId, city = '', level = '', onClose, onTakeInterview }) {
  const [detail, setDetail] = useState(null)
  const [postings, setPostings] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [searchQ, setSearchQ] = useState('')
  const [sourceFilter, setSourceFilter] = useState('all')
  const [workModeFilter, setWorkModeFilter] = useState('all')
  const [levelFilter, setLevelFilter] = useState(level || '')
  const [hasSalaryOnly, setHasSalaryOnly] = useState(false)
  const [sortBy, setSortBy] = useState('newest')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    setLevelFilter(level || '')
    setPage(1)
  }, [level, roleFamilyId])

  useEffect(() => {
    if (!roleFamilyId) return undefined
    let active = true
    setLoading(true)
    setError('')
    const qs = postingsQuery(city, levelFilter, page, {
      q: searchQ,
      source: sourceFilter,
      work_mode: workModeFilter,
      has_salary: hasSalaryOnly,
      sort: sortBy,
    })
    Promise.all([
      fetch(`/api/market/roles/${encodeURIComponent(roleFamilyId)}`).then(async (r) => {
        if (!r.ok) throw new Error('Failed to load role market details.')
        return r.json()
      }),
      fetch(`/api/market/roles/${encodeURIComponent(roleFamilyId)}/postings?${qs}`).then(async (r) => {
        if (!r.ok) throw new Error('Could not load postings for these filters.')
        return r.json()
      }),
    ])
      .then(([d, p]) => {
        if (!active) return
        setDetail(d)
        setPostings(p.items || [])
        setTotal(p.total || 0)
      })
      .catch((e) => {
        if (!active) return
        setError(e.message || 'Unable to load market data.')
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => { active = false }
  }, [roleFamilyId, city, levelFilter, page, searchQ, sourceFilter, workModeFilter, hasSalaryOnly, sortBy])

  if (!roleFamilyId) return null
  const deepLinks = buildDeepSearchLinks(detail?.display_name || roleFamilyId, city)

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
      <div className="bg-[#F4F0EA] border-[3px] border-black rounded-2xl shadow-[8px_8px_0px_0px_#000] max-w-4xl w-full max-h-[90vh] overflow-y-auto p-6 space-y-5">
        <div className="flex items-start justify-between gap-4 border-b-2 border-black pb-4">
          <div>
            <h2 className="text-2xl font-black text-black uppercase">
              {detail?.display_name || roleFamilyId}
            </h2>
            {detail && (
              <p className="text-xs font-bold text-slate-700 mt-1">{detail.description}</p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close role details"
            className="p-2 bg-white border-2 border-black rounded-lg hover:bg-[#FFE600]"
          >
            <X className="w-5 h-5 stroke-[2.5]" />
          </button>
        </div>

        {loading && <div className="py-10 text-center text-xs font-black uppercase">Loading real market data...</div>}
        {error && (
          <div className="p-3 bg-[#FEE2E2] border-2 border-black rounded-xl text-xs font-bold flex items-center gap-2">
            <ShieldAlert className="w-4 h-4 text-red-700" />
            <span>{error}</span>
          </div>
        )}

        {detail && !loading && (
          <>
            {/* Summary Metrics */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="bg-white border-2 border-black rounded-xl p-3 shadow-[3px_3px_0px_0px_#000]">
                <div className="text-[10px] font-black uppercase text-slate-500">Demand</div>
                <div className="text-lg font-black text-black">
                  {formatOpenPostingsLabel(total, city || 'India / Global')}
                </div>
                <div className="text-[10px] font-bold text-slate-600 mt-0.5">
                  +{detail.new_last_7d || 0} in last 7 days across all cities and levels
                </div>
              </div>
              <div className="bg-white border-2 border-black rounded-xl p-3 shadow-[3px_3px_0px_0px_#000]">
                <div className="text-[10px] font-black uppercase text-slate-500">Median Salary (all postings)</div>
                <div className="text-lg font-black text-black">
                  {detail.median_salary ? formatSalaryRange(detail.median_salary, detail.median_salary, detail.salary_currency || 'INR') : 'Not disclosed'}
                </div>
              </div>
              <div className="bg-white border-2 border-black rounded-xl p-3 shadow-[3px_3px_0px_0px_#000]">
                <div className="text-[10px] font-black uppercase text-slate-500">Interview Coverage</div>
                <div className="text-lg font-black text-black">
                  {detail.coverage_questions} dataset Qs
                </div>
                <div className="text-[10px] font-bold mt-0.5">
                  {detail.interview_supported ? 'Mock interview ready' : 'Coming soon (expanding bank)'}
                </div>
              </div>
            </div>

            {detail.is_stale && (
              <div className="p-2.5 bg-[#FEF9C3] border-2 border-black rounded-lg text-[11px] font-bold">
                Market data {detail.data_as_of ? `last updated ${new Date(detail.data_as_of).toLocaleString()}` : 'has not completed an ingestion run yet'}. Counts reflect active rows in the database only.
              </div>
            )}

            {/* Top Skills & Top Companies */}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div className="bg-white border-2 border-black rounded-xl p-4 space-y-2">
                <h3 className="text-xs font-black uppercase flex items-center gap-1.5">
                  <TrendingUp className="w-4 h-4" /> Top Requested Skills
                </h3>
                <div className="flex flex-wrap gap-1.5">
                  {(detail.top_skills?.length ? detail.top_skills : (detail.skills_required || []).map((n) => ({ name: n, count: 0 }))).slice(0, 12).map((sk) => (
                    <span key={sk.name} className="px-2 py-0.5 bg-[#F4F0EA] border border-black rounded text-[10px] font-black">
                      {sk.name}{sk.count > 0 ? ` (${sk.count})` : ''}
                    </span>
                  ))}
                </div>
              </div>
              <div className="bg-white border-2 border-black rounded-xl p-4 space-y-2">
                <h3 className="text-xs font-black uppercase flex items-center gap-1.5">
                  <Building2 className="w-4 h-4" /> Top Hiring Companies
                </h3>
                {detail.top_companies?.length ? (
                  <ul className="space-y-1 text-xs font-bold">
                    {detail.top_companies.slice(0, 6).map((c) => (
                      <li key={c.name} className="flex justify-between">
                        <span className="truncate">{c.name}</span>
                        <span className="font-mono text-slate-600">{c.count}</span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-xs font-bold text-slate-500">No active postings indexed for this role yet.</p>
                )}
              </div>
            </div>

            {/* Active Postings */}
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-black uppercase">Active Postings ({total})</h3>
                <span className="text-[10px] font-bold text-slate-600">
                  {detail.sources?.includes('adzuna') && <MarketSource source="adzuna" statistics />}
                </span>
              </div>
              <div className="p-2.5 bg-white border-2 border-black rounded-xl flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  value={searchQ}
                  onChange={(e) => { setSearchQ(e.target.value); setPage(1) }}
                  placeholder="Search title, company, skill..."
                  className="flex-1 min-w-[150px] px-2.5 py-1 bg-[#F4F0EA] border-2 border-black rounded-lg text-[11px] font-bold outline-none"
                />
                <select
                  value={sourceFilter}
                  onChange={(e) => { setSourceFilter(e.target.value); setPage(1) }}
                  aria-label="Filter by source"
                  className="px-2 py-1 bg-[#F4F0EA] border-2 border-black rounded-lg text-[10px] font-black uppercase"
                >
                  <option value="all">All Sources</option>
                  <option value="adzuna">Adzuna</option>
                  <option value="jooble">Jooble</option>
                  <option value="arbeitnow">Arbeitnow</option>
                  <option value="remotive">Remotive</option>
                  <option value="jobicy">Jobicy</option>
                  <option value="themuse">The Muse</option>
                </select>
                <select
                  value={workModeFilter}
                  onChange={(e) => { setWorkModeFilter(e.target.value); setPage(1) }}
                  aria-label="Filter by work mode"
                  className="px-2 py-1 bg-[#F4F0EA] border-2 border-black rounded-lg text-[10px] font-black uppercase"
                >
                  <option value="all">Any Mode</option>
                  <option value="Remote">Remote</option>
                  <option value="Hybrid">Hybrid</option>
                  <option value="Onsite">Onsite</option>
                </select>
                <select
                  value={levelFilter}
                  onChange={(e) => { setLevelFilter(e.target.value); setPage(1) }}
                  aria-label="Filter by level"
                  className="px-2 py-1 bg-[#F4F0EA] border-2 border-black rounded-lg text-[10px] font-black uppercase"
                >
                  <option value="">Any Level</option>
                  <option value="Intern">Intern</option>
                  <option value="Entry">Entry / Junior</option>
                  <option value="Mid">Mid</option>
                  <option value="Senior">Senior</option>
                </select>
                <select
                  value={sortBy}
                  onChange={(e) => { setSortBy(e.target.value); setPage(1) }}
                  aria-label="Sort postings"
                  className="px-2 py-1 bg-[#FFE600] border-2 border-black rounded-lg text-[10px] font-black uppercase"
                >
                  <option value="newest">Sort: Newest</option>
                  <option value="salary_desc">Sort: Highest Salary</option>
                  <option value="salary_asc">Sort: Lowest Salary</option>
                  <option value="company">Sort: Company A–Z</option>
                  <option value="title">Sort: Title A–Z</option>
                </select>
                <label className="inline-flex items-center gap-1 text-[10px] font-black uppercase cursor-pointer">
                  <input
                    type="checkbox"
                    checked={hasSalaryOnly}
                    onChange={(e) => { setHasSalaryOnly(e.target.checked); setPage(1) }}
                    className="accent-black"
                  />
                  <span>Salary only</span>
                </label>
              </div>
              {postings.length === 0 ? (
                <div className="bg-white border-2 border-dashed border-black rounded-xl p-6 text-center text-xs font-bold text-slate-600">
                  No active postings stored yet for this filter. Use the external search links below or ask an admin to run market ingestion.
                </div>
              ) : (
                <div className="space-y-2">
                  {postings.map((p) => (
                    <div key={p.id} className="bg-white border-2 border-black rounded-xl p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                      <div className="space-y-0.5 min-w-0">
                        <div className="font-black text-sm text-black truncate">{p.title}</div>
                        <div className="text-[11px] font-bold text-slate-600 flex flex-wrap items-center gap-2">
                          <span>{p.company}</span>
                          {p.location_city && (
                            <span className="inline-flex items-center gap-0.5"><MapPin className="w-3 h-3" />{p.location_city}</span>
                          )}
                          <span className="px-1.5 py-0.5 bg-[#F4F0EA] border border-black rounded text-[10px] uppercase">{p.work_mode}</span>
                          <span>{formatVacanciesLabel(p.vacancies_stated)}</span>
                        </div>
                        <div className="text-[10px] font-bold text-slate-500">
                          {formatSalaryRange(p.salary_min, p.salary_max, p.salary_currency || 'INR')} • Source:{' '}
                          <MarketSource source={p.source} />
                        </div>
                      </div>
                      <a
                        href={p.apply_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="px-3 py-1.5 bg-[#FFE600] border-2 border-black rounded-lg text-[11px] font-black uppercase inline-flex items-center gap-1 shrink-0 hover:bg-[#ffdf00]"
                      >
                        Apply <ExternalLink className="w-3 h-3" />
                      </a>
                    </div>
                  ))}
                </div>
              )}
              {total > 10 && (
                <div className="flex justify-end gap-2 pt-2">
                  <button
                    type="button"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                    className="px-3 py-1 bg-white border-2 border-black rounded text-xs font-black disabled:opacity-40"
                  >
                    Prev
                  </button>
                  <button
                    type="button"
                    disabled={page * 10 >= total}
                    onClick={() => setPage((p) => p + 1)}
                    className="px-3 py-1 bg-white border-2 border-black rounded text-xs font-black disabled:opacity-40"
                  >
                    Next
                  </button>
                </div>
              )}
            </div>

            {/* External Search Deep Links */}
            <div className="flex flex-wrap items-center gap-2 pt-2 border-t-2 border-black">
              <span className="text-[10px] font-black uppercase text-slate-600">Search externally:</span>
              {deepLinks.map((lk) => (
                <a
                  key={lk.name}
                  href={lk.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="px-2.5 py-1 bg-white border-2 border-black rounded-lg text-[10px] font-black hover:bg-[#FEF9C3] inline-flex items-center gap-1"
                >
                  {lk.name} <ExternalLink className="w-2.5 h-2.5" />
                </a>
              ))}
            </div>

            {/* Action Footer */}
            <div className="flex justify-end gap-3 pt-2">
              <button
                type="button"
                onClick={onClose}
                className="px-4 py-2 bg-white border-2 border-black rounded-xl text-xs font-black uppercase"
              >
                Close
              </button>
              <button
                type="button"
                disabled={!detail.interview_supported}
                onClick={() => onTakeInterview?.(detail)}
                className="px-5 py-2 bg-[#FFE600] border-2 border-black rounded-xl text-xs font-black uppercase shadow-[3px_3px_0px_0px_#000] disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center gap-1.5"
              >
                <CheckCircle2 className="w-4 h-4" />
                {detail.interview_supported ? 'Take Mock Interview' : 'Mock Interview Coming Soon'}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
