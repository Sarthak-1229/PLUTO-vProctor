import { test, expect } from '@playwright/test'

test('practice shell loads cleanly without @latest CDN requests or localStorage access token', async ({ page }) => {
  const cdnHits = []
  page.on('request', (req) => {
    if (req.url().includes('cdn.jsdelivr.net') || req.url().includes('@latest')) {
      cdnHits.push(req.url())
    }
  })

  await page.route('**/api/auth/config', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        auth_enabled: false,
        auth_token_storage: 'memory',
        hosted_rooms_enabled: false,
        live_media_enabled: false,
        demo_credentials_enabled: false,
      }),
    }),
  )
  await page.route('**/api/market/roles**', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        roles: [
          {
            id: 'backend-developer',
            display_name: 'Backend Developer',
            interview_supported: true,
            coverage_questions: 120,
            open_postings: 0,
            skills_required: ['Python', 'SQL'],
            skills_preferred: ['Docker'],
            question_domains: ['Databases', 'Backend'],
          },
        ],
        sources: [],
        sources_enabled: false,
        market_data_available: false,
        data_as_of: null,
        is_stale: false,
      }),
    }),
  )
  await page.route('**/api/jobs**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }),
  )

  await page.goto('/')
  await expect(page.getByRole('heading', { name: /Role Families/i })).toBeVisible()
  const storedToken = await page.evaluate(() => window.localStorage.getItem('pluto_access_token'))
  expect(storedToken).toBeNull()
  expect(cdnHits).toEqual([])
})

test('two-tab login and logout syncs across tabs via BroadcastChannel with memory-only token', async ({ context }) => {
  const page1 = await context.newPage()
  const page2 = await context.newPage()

  for (const p of [page1, page2]) {
    await p.route('**/api/auth/config', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          auth_enabled: true,
          auth_token_storage: 'memory',
          hosted_rooms_enabled: false,
          live_media_enabled: false,
          demo_credentials_enabled: false,
        }),
      }),
    )
    await p.route('**/api/auth/refresh', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          access_token: 'fake-mem-token',
          user: { id: 'u1', email: 'test@example.com', full_name: 'Test User', role: 'candidate' },
        }),
      }),
    )
    await p.route('**/api/market/roles**', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ roles: [], sources: [], sources_enabled: false, market_data_available: false }),
      }),
    )
    await p.route('**/api/jobs**', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }),
    )
  }

  await page1.goto('/login')
  await page2.goto('/login')

  // Simulate login broadcast from Tab 1 -> Tab 2 must receive LOGIN and never store access token in localStorage
  await page1.evaluate(() => {
    const ch = new BroadcastChannel('pluto_auth')
    ch.postMessage({
      type: 'LOGIN',
      user: { id: 'u1', email: 'test@example.com', full_name: 'Test User', role: 'candidate' },
      ts: Date.now(),
    })
  })
  await expect(page2).not.toHaveURL(/\/login/, { timeout: 5000 })
  const tokTab2 = await page2.evaluate(() => window.localStorage.getItem('pluto_access_token'))
  expect(tokTab2).toBeNull()

  // Simulate logout broadcast from Tab 2 -> Tab 1 must clear user & land on /login
  await page2.evaluate(() => {
    const ch = new BroadcastChannel('pluto_auth')
    ch.postMessage({ type: 'LOGOUT', ts: Date.now() })
  })
  await expect(page1).toHaveURL(/\/login/, { timeout: 5000 })
})

test('fake camera and microphone devices are accessible via Chromium media flags', async ({ page }) => {
  await page.route('**/api/auth/config', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ auth_enabled: false, auth_token_storage: 'memory' }),
    }),
  )
  await page.route('**/api/market/roles**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ roles: [], sources: [] }) }),
  )
  await page.route('**/api/jobs**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }),
  )
  await page.goto('/')
  const ok = await page.evaluate(async () => {
    const stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true })
    const tracks = stream.getTracks().length
    stream.getTracks().forEach((t) => t.stop())
    return tracks >= 2
  })
  expect(ok).toBe(true)
})
