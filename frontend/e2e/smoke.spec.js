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
  await expect(page.getByTestId('compact-step-pill')).toBeVisible()
  // Open left slide-out drawer and confirm History/Tools are inside, then close with Escape
  await page.getByTestId('nav-drawer-toggle').click()
  const drawer = page.locator('#pluto-side-drawer')
  await expect(drawer).toHaveAttribute('aria-hidden', 'false')
  await expect(drawer.getByRole('button', { name: /History/i })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(drawer).toHaveAttribute('aria-hidden', 'true')
  const storedToken = await page.evaluate(() => window.localStorage.getItem('pluto_access_token'))
  expect(storedToken).toBeNull()
  expect(cdnHits).toEqual([])
})

test('incomplete candidate is redirected to /profile?onboarding=1 until resume and profile are complete', async ({ page }) => {
  await page.route('**/api/auth/config', (route) =>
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
  await page.route('**/api/auth/refresh', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        access_token: 'fake-mem-token',
        user: { id: 'u_new', email: 'new@example.com', full_name: 'New Candidate', role: 'candidate' },
      }),
    }),
  )
  await page.route('**/api/candidate/profile', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        profile: { full_name: 'New Candidate', technical_skills: [], profile_completed: false },
        active_resume: null,
        has_active_resume: false,
        onboarding_complete: false,
      }),
    }),
  )
  await page.route('**/api/jobs/recommendations**', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ source_type: 'catalog_fallback', candidate_skills: [], recommendations: [] }),
    }),
  )
  await page.route('**/api/market/roles**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ roles: [], sources: [] }) }),
  )
  await page.route('**/api/jobs**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }),
  )
  await page.addInitScript(() => {
    document.cookie = 'pluto_csrf_token=fake-csrf; path=/'
  })
  await page.goto('/')
  await expect(page).toHaveURL(/\/profile\?onboarding=1/, { timeout: 5000 })
  await expect(page.getByTestId('onboarding-required-banner')).toBeVisible()
  await page.getByTestId('nav-drawer-toggle').click()
  const drawer = page.locator('#pluto-side-drawer')
  await expect(drawer.getByRole('button', { name: /Join Room/i })).toBeVisible()
  await expect(drawer.getByRole('button', { name: /Resumes/i })).toBeVisible()
  await expect(drawer.getByRole('button', { name: /Jobs/i })).toBeVisible()
  await expect(drawer.getByRole('button', { name: /Roadmap/i })).toBeVisible()
  await expect(drawer.getByRole('button', { name: /Sign Out/i })).toBeVisible()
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
    await p.route('**/api/candidate/profile', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          profile: { full_name: 'Test User', technical_skills: ['Python'], profile_completed: true },
          active_resume: { id: 'res_1', original_filename: 'resume.pdf', skills_count: 1 },
          has_active_resume: true,
          onboarding_complete: true,
        }),
      }),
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
