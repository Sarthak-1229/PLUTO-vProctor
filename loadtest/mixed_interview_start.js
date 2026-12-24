import http from 'k6/http';
import { check, sleep } from 'k6';

/**
 * Mixed interview-start load test (10 concurrent candidates starting role-backed sessions).
 * Requires staging/local server + test candidate credentials (do NOT run against prod unapproved).
 */
export const options = {
  vus: 10,
  duration: '60s',
  thresholds: {
    http_req_failed: ['rate<0.02'],
    http_req_duration: ['p(95)<2500'],
  },
};

const BASE_URL = (__ENV.BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
const TOKEN = __ENV.ACCESS_TOKEN || '';

export default function () {
  const headers = { 'Content-Type': 'application/json' };
  if (TOKEN) headers.Authorization = `Bearer ${TOKEN}`;

  const startRes = http.post(
    `${BASE_URL}/api/interview/start-for-role`,
    JSON.stringify({ role_family_id: 'backend-developer', candidate_name: `LoadVU_${__VU}` }),
    { headers },
  );
  check(startRes, { 'start-for-role 200 or 429': (r) => r.status === 200 || r.status === 429 });
  sleep(2);
}
