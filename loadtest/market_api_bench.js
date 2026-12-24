import http from 'k6/http';
import { check, sleep } from 'k6';

/**
 * Market API benchmark (gate: p95 < 300 ms, error rate < 1%).
 * Run: k6 run -e BASE_URL=https://staging.example.com loadtest/market_api_bench.js
 */
export const options = {
  stages: [
    { duration: '15s', target: 50 },
    { duration: '45s', target: 100 },
    { duration: '15s', target: 0 },
  ],
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<300'],
  },
};

const BASE_URL = (__ENV.BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');

export default function () {
  const endpoints = [
    '/api/market/roles',
    '/api/market/roles/backend-developer',
    '/api/market/roles/backend-developer/postings?page=1&page_size=20',
    '/api/market/skills/trending?limit=25',
  ];
  const url = `${BASE_URL}${endpoints[__ITER % endpoints.length]}`;
  const res = http.get(url);
  check(res, { 'status is 200 or 304': (r) => r.status === 200 || r.status === 304 });
  sleep(0.2);
}
