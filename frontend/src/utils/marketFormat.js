/**
 * Formatting helpers for real job-market numbers, vacancies, freshness, and attribution (P6).
 */
export function postingsQuery(city, level, page, extra = {}) {
  const params = new URLSearchParams()
  if (city) params.set('city', city)
  if (level) params.set('level', level)
  if (extra.work_mode && extra.work_mode !== 'all') params.set('work_mode', extra.work_mode)
  if (extra.source && extra.source !== 'all') params.set('source', extra.source)
  if (extra.q && extra.q.trim()) params.set('q', extra.q.trim())
  if (extra.has_salary) params.set('has_salary', 'true')
  if (extra.min_salary) params.set('min_salary', String(extra.min_salary))
  if (extra.sort && extra.sort !== 'newest') params.set('sort', extra.sort)
  params.set('page', String(page))
  params.set('page_size', String(extra.page_size || 10))
  return params.toString()
}

export function formatOpenPostingsLabel(count, cityLabel = 'India') {
  const n = Number(count || 0)
  if (!Number.isFinite(n) || n <= 0) return 'No active postings indexed yet'
  return `${n.toLocaleString('en-IN')} open ${n === 1 ? 'posting' : 'postings'} in ${cityLabel}`
}

export function formatVacanciesLabel(vacanciesStated) {
  if (typeof vacanciesStated === 'number' && Number.isFinite(vacanciesStated) && vacanciesStated > 0) {
    return `${vacanciesStated} ${vacanciesStated === 1 ? 'vacancy' : 'vacancies'} stated in posting`
  }
  return 'Vacancies: not disclosed'
}

export function formatSalaryRange(min, max, currency = 'INR') {
  const fmt = (v) => {
    if (currency === 'INR' && v >= 100000) return `₹${(v / 100000).toFixed(1)} LPA`
    return `${currency === 'INR' ? '₹' : `${currency} `}${Math.round(v).toLocaleString('en-IN')}`
  }
  if (typeof min === 'number' && typeof max === 'number' && max > 0) {
    return min === max ? fmt(min) : `${fmt(min)} – ${fmt(max)}`
  }
  if (typeof min === 'number' && min > 0) return `From ${fmt(min)}`
  if (typeof max === 'number' && max > 0) return `Up to ${fmt(max)}`
  return 'Salary not disclosed'
}

export function buildDeepSearchLinks(roleTitle, city = '') {
  const q = encodeURIComponent(roleTitle || 'software engineer')
  const loc = encodeURIComponent(city && city !== 'All' ? city : 'India')
  return [
    { name: 'Naukri', url: `https://www.naukri.com/${(roleTitle || 'software-engineer').toLowerCase().replace(/[^a-z0-9]+/g, '-')}-jobs` },
    { name: 'LinkedIn', url: `https://www.linkedin.com/jobs/search/?keywords=${q}&location=${loc}` },
    { name: 'Internshala', url: `https://internshala.com/jobs/${(roleTitle || 'software-development').toLowerCase().replace(/[^a-z0-9]+/g, '-')}-jobs/` },
    { name: 'Wellfound', url: `https://wellfound.com/jobs?query=${q}` },
  ]
}
