# PLUTO vProctor Load Tests

> **Safety rule:** Do **not** run load tests against production without explicit approval. Use a local instance first.

## Install k6 (Windows)
```powershell
winget install k6.k6
```

## Scenarios

### 1. Browse (`browse.js`)
50 virtual users: login → list roles → recommendations → live jobs.

Run against a local backend:
```powershell
k6 run `
  -e BASE_URL=http://127.0.0.1:8000 `
  -e TEST_EMAIL=your-local-user@example.com `
  -e TEST_PASSWORD=your-local-password `
  loadtest/browse.js
```

To save baseline results:
```powershell
k6 run --summary-export dev-docs/loadtest/browse-local-summary.json `
  -e BASE_URL=http://127.0.0.1:8000 `
  loadtest/browse.js
```

*(Note: `TEST_EMAIL` and `TEST_PASSWORD` are optional; if omitted, only public browse endpoints are tested.)*
