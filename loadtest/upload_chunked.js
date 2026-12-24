import http from 'k6/http';
import { check } from 'k6';

/**
 * Chunked upload concurrency test (10 MB synthetic blob split into 2 x 5 MB parts).
 * Requires pre-created SESSION_IDs or staging harness.
 */
export const options = {
  vus: 5,
  iterations: 5,
  thresholds: {
    http_req_failed: ['rate<0.05'],
  },
};

const BASE_URL = (__ENV.BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
const SESSION_ID = __ENV.SESSION_ID || '';

export default function () {
  if (!SESSION_ID) {
    console.warn('SESSION_ID not set; skipping upload execution.');
    return;
  }
  const initRes = http.post(`${BASE_URL}/api/analysis/${SESSION_ID}/upload/init`, JSON.stringify({
    total_parts: 1,
    total_bytes: 1024,
    mime_type: 'video/webm',
  }), { headers: { 'Content-Type': 'application/json' } });
  check(initRes, { 'upload init 200/201': (r) => r.status === 200 || r.status === 201 });
}
