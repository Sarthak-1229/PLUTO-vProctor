import test from 'node:test'
import assert from 'node:assert/strict'
import {
  formatOpenPostingsLabel,
  postingsQuery,
  formatVacanciesLabel,
  formatSalaryRange,
  buildDeepSearchLinks,
} from '../src/utils/marketFormat.js'

test('postingsQuery keeps both filters and pagination when opening role details', () => {
  const params = new URLSearchParams(postingsQuery('Delhi & NCR', 'mid', 3))
  assert.deepEqual(Object.fromEntries(params), { city: 'Delhi & NCR', level: 'mid', page: '3', page_size: '10' })
  assert.equal(postingsQuery('', '', 1), 'page=1&page_size=10')
})

test('formatOpenPostingsLabel never labels counts as seats and handles zero honestly', () => {
  assert.equal(formatOpenPostingsLabel(0), 'No active postings indexed yet')
  assert.equal(formatOpenPostingsLabel(1, 'Bengaluru'), '1 open posting in Bengaluru')
  assert.match(formatOpenPostingsLabel(1240, 'India'), /1,240 open postings in India/)
  assert.doesNotMatch(formatOpenPostingsLabel(50), /seat/i)
})

test('formatVacanciesLabel shows stated counts or not disclosed', () => {
  assert.equal(formatVacanciesLabel(null), 'Vacancies: not disclosed')
  assert.equal(formatVacanciesLabel(0), 'Vacancies: not disclosed')
  assert.equal(formatVacanciesLabel(12), '12 vacancies stated in posting')
  assert.equal(formatVacanciesLabel(1), '1 vacancy stated in posting')
})

test('formatSalaryRange formats INR LPA and handles missing values', () => {
  assert.equal(formatSalaryRange(null, null), 'Salary not disclosed')
  assert.equal(formatSalaryRange(600000, 1200000, 'INR'), '₹6.0 LPA – ₹12.0 LPA')
})

test('buildDeepSearchLinks includes Naukri/LinkedIn/Internshala/Wellfound search links', () => {
  const links = buildDeepSearchLinks('Backend Developer', 'Pune')
  assert.deepEqual(links.map((l) => l.name), ['Naukri', 'LinkedIn', 'Internshala', 'Wellfound'])
  assert.match(links[0].url, /naukri\.com/)
})
