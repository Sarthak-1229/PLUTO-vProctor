import http from 'k6/http';
import { check, sleep } from 'k6';

/**
 * PLUTO vProctor — Browse Load-Test Scenario (from 02_HARDENING_TASKS.md §G)
 *
 * 50 virtual users: login -> list roles -> open recommendations -> open live jobs.
 *
 * Run against LOCAL instance ONLY unless explicitly approved for staging/prod:
 *   k6 run -e BASE_URL=http://127.0.0.1:8000 -e TEST_EMAIL=... -e TEST_PASSWORD=... loadtest/browse.js
 */
export const options = {
  stages: [
    { duration: '20s', target: 50 },
    { duration: '60s', target: 50 },
    { duration: '15s', target: 0 },
  ],
  thresholds: {
    http_req_failed: ['rate<0.02'],
    http_req_duration: ['p(95)<2000'],
  },
};

const BASE_URL = (__ENV.BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
const TEST_EMAIL = __ENV.TEST_EMAIL || '';
const TEST_PASSWORD = __ENV.TEST_PASSWORD || '';

export function setup() {
  if (!TEST_EMAIL || !TEST_PASSWORD) {
    console.warn('TEST_EMAIL / TEST_PASSWORD not provided; authenticated routes will be skipped.');
    return { token: null };
  }
  const res = http.post(
    `${BASE_URL}/api/auth/login`,
    JSON.stringify({ email: TEST_EMAIL, password: TEST_PASSWORD }),
    { headers: { 'Content-Type': 'application/json' } }
  );
  check(res, { 'setup login status 200': (r) => r.status === 200 });
  const body = res.json() || {};
  return { token: body.access_token || null };
}

export default function (data) {
  const headers = data.token ? { Authorization: `Bearer ${data.token}` } : {};

  // 1. List roles
  const jobsRes = http.get(`${BASE_URL}/api/jobs`, { headers });
  check(jobsRes, {
    'GET /api/jobs 200': (r) => r.status === 200,
  });

  // 2. Recommendations (authenticated)
  if (data.token) {
    const recRes = http.get(`${BASE_URL}/api/jobs/recommendations`, { headers });
    check(recRes, {
      'GET /api/jobs/recommendations 200': (r) => r.status === 200,
    });
  }

  // 3. Live external jobs
  const liveRes = http.get(`${BASE_URL}/api/jobs/live`, { headers });
  check(liveRes, {
    'GET /api/jobs/live 200': (r) => r.status === 200,
  });

  sleep(1);
}
