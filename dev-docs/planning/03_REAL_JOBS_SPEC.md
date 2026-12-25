# 03 — Real Job-Market Integration (P6)

## 1. Goals
1. Replace the invented roles/companies in `backend/app/data/jobs.json` with **real role families** backed by **real postings**.
2. Show candidates which roles are actually in demand (India first), how many open postings exist, and let them take a mock interview for that role.
3. Never show a made-up number.

## 2. What is and isn't possible (read before building)

| Want | Reality | Decision |
|---|---|---|
| Pull jobs from **Naukri.com** | Naukri has no public API for third parties. Scraping it violates its terms and is actively blocked (CAPTCHAs, bot detection). It would also break without warning in production. | **Do not scrape.** Keep Naukri as a "Search on Naukri" deep link. If you want Naukri data itself, the legitimate route is a partnership/licensed feed from Info Edge (Naukri's parent); the owner must pursue that separately. Build the ingestion layer behind a `JobSource` interface so such a feed can be added later without redesign. |
| Real India postings | Adzuna has an official, key-based API with an India endpoint (country code `in`), plus category, company, and salary-histogram endpoints. Free tier is rate-limited; paid plans exist. | **Primary source.** |
| Postings that originate on Naukri/LinkedIn/Indeed | Aggregators that index Google for Jobs (e.g. JSearch via RapidAPI/OpenWebNinja) return listings that include those boards, under their own paid plans and terms. | **Optional paid source.** Antigravity: check current pricing, India coverage, and the provider's terms on storing/displaying results before enabling. |
| Another India source | Jooble offers an API with a free key and India coverage. | **Optional secondary.** Verify current terms and limits. |
| "How many **seats** are available" | Almost no board exposes vacancies per posting. Adzuna and most APIs don't. | Show two honest numbers: **(a) Open postings** = count from the API/DB for that role + location. **(b) Vacancies** = only when a posting text states it (regex, e.g. "12 openings", "10 vacancies"); otherwise "not disclosed". Never label posting counts as "seats". |

Existing sources (Arbeitnow, Remotive, Jobicy, The Muse) stay as secondary "Remote / Global" feeds. They are not India-relevant.

Check each provider's attribution and caching rules (e.g. Adzuna requires linking back and showing source). Implement what the terms require.

## 3. Data model (Alembic migration `0004_real_jobs`)

```
role_families
  id (pk, slug e.g. "backend-developer"), display_name, description,
  aliases_json            -- Naukri-style titles: "Python Developer", "Java Backend Engineer"...
  skills_required_json, skills_preferred_json,
  question_domains_json   -- maps to dataset domains (Security, Databases, ...)
  seniority_levels_json   -- fresher / mid / senior
  coverage_questions int  -- computed: number of dataset Q&As available for those domains
  interview_supported bool-- coverage >= threshold (default: >=40 Qs across >=2 domains)
  is_active

job_postings   (replaces/extends external_job_postings)
  id (pk "{source}_{hash}"), source, external_id, title, normalized_title,
  company, location_city, location_state, country, work_mode, level,
  role_family_id (fk, nullable)  -- null = unmapped
  mapping_score float, mapping_method text,
  skills_json, salary_min, salary_max, salary_currency,
  vacancies_stated int null,     -- only from explicit text/field
  apply_url, description_excerpt, posted_at,
  first_seen_at, last_seen_at, is_active, content_hash

role_market_stats    (rebuilt after every ingestion)
  role_family_id, city (nullable = all India), window ("30d"),
  open_postings int, new_last_7d int, top_companies_json, top_skills_json,
  median_salary, computed_at, source_breakdown_json

ingestion_runs
  id, source, started_at, finished_at, status, fetched, inserted, updated,
  deactivated, error
```
Migration plan for sessions: `Job` rows are referenced by old sessions/reports. **Do not delete them.** Add `sessions.role_family_id` (nullable), keep `job_id` for history, mark the 18 fictional jobs `is_legacy=true`, hide them from selection. New sessions use `role_family_id`.

## 4. Role taxonomy (replacing the 18 fictional roles)
Start with ~25–30 real IT role families, written as data (`backend/app/data/role_families.json`), for example: Backend Developer (Python/Java/Node), Frontend Developer (React), Full-Stack Developer, Data Analyst, Data Scientist, ML Engineer, DevOps Engineer, Cloud Engineer, Cybersecurity Analyst, SOC Analyst, Penetration Tester, QA/Automation Engineer, Database Administrator, Network Engineer, Blockchain Developer, Bioinformatics Analyst, Android/iOS Developer, Embedded/Systems Engineer, Site Reliability Engineer.

For each: Naukri-style aliases, required/preferred skills, level split (fresher/mid/senior), and `question_domains`.

**Coverage gate (important).** Your Q&A bank is 48% Security and has 17 Bioinformatics, 42 OOP, 51 DSA items. A "React Developer" interview built from 98 generic web questions is thin. Compute `coverage_questions` per family; show the mock-interview button only when `interview_supported`; otherwise show the role's market data with "Mock interview coming soon". Log unmet demand (which unsupported roles candidates open) to prioritise new question content. Expanding the bank for under-covered families is a separate content track and must use properly licensed or self-authored Q&As, not LLM-invented ones (the project's own rule).

Expand `skills_taxonomy.json` from 30 skills to 150+ (languages, frameworks, cloud, DBs, tools) with aliases, since skill extraction quality drives mapping and resume matching.

## 5. Ingestion architecture

```
Scheduler (Catalyst Cron or worker cron, every 6 h; per-source stagger)
   -> JobSource.fetch(query_plan)  [Adzuna IN, Jooble IN, JSearch IN (optional), Arbeitnow, Remotive, Jobicy, TheMuse]
   -> normalize() -> dedupe -> extract_skills() -> map_role_family() -> upsert
   -> deactivate unseen -> rebuild role_market_stats -> write ingestion_runs
User requests -> read DB only (never call external APIs)
```

- `JobSource` interface: `name`, `rate_limit`, `fetch(plan) -> Iterable[RawJob]`, `health()`. One class per source; sources enabled via env; each wrapped in timeout (10 s), retries (3, backoff), and a circuit breaker so one failing source never blocks others.
- **Query plan (India).** For each role family × each of the top cities (Bengaluru, Hyderabad, Pune, Mumbai, Delhi-NCR, Chennai, Kolkata, Ahmedabad) plus "India (all)", query using the family's aliases. Use pagination up to a cap. Budget the calls against the provider's quota and spread them across the cycle. Use the API's reported total `count` for `open_postings` on role × city queries, and store individual postings for the listing view.
- **Dedupe:** key on `(source, external_id)`; cross-source near-duplicates on normalized `(title, company, city)` hash; keep the one with the richest data.
- **Freshness:** `last_seen_at` updated each time a posting is returned. A posting not seen in 2 consecutive runs, or older than 30 days, becomes `is_active=false`. Stats use active postings only.
- **Vacancy extraction:** regex for patterns like `(\d{1,4})\s*(openings?|vacancies|positions)`; validate range 1–5000; store in `vacancies_stated`, else null.
- **Cold start:** run an initial ingestion at deploy time through the worker, not in a web request. UI shows "Data last updated {time} from {sources}".
- **Failure policy:** if every source fails, keep serving the last good data and flag the staleness; raise an alert if no successful run in 24 h.
- **Secrets:** `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`, `JOOBLE_KEY`, `JSEARCH_KEY` via Catalyst env/secrets.

## 6. Role mapping (fix for J-3)
Replace `_map_to_local_job_id` with `map_role_family(title, skills, families)`:
1. Normalize the title (lowercase, strip seniority words and punctuation, tokenize).
2. Score each family: exact alias match 10; alias fuzzy match (`rapidfuzz` ratio ≥ 88) 6; whole-token title overlap 2 each; required-skill hits 3 each (capped); preferred 1 each. **Match whole tokens only.** Never use substring tests such as `"ml" in title`.
3. Accept only if score ≥ threshold **and** the margin over the runner-up ≥ 2; otherwise `role_family_id = NULL` (unmapped). Never fall back to "first role".
4. Store `mapping_score` and `mapping_method` for debugging.

**Required unit tests**
| Title | Expected |
|---|---|
| "HTML Developer" | Frontend Developer, **not** ML Engineer |
| "XML Integration Engineer" | not ML Engineer |
| "Machine Learning Engineer" | ML Engineer |
| "Sr. Python Backend Developer" | Backend Developer |
| "Sales Manager" | unmapped (null) |
| "Data Entry Operator" | unmapped (not Data Analyst) |
| "SOC Analyst L1" | Cybersecurity / SOC |
Build a labelled evaluation set of ≥ 200 real titles from the first ingestion, hand-label 200, and report precision/recall of the mapper in `docs/`. Target precision ≥ 95% on mapped postings.

## 7. API
- `GET /api/market/roles?city=&level=&q=` → role families with `open_postings`, `new_last_7d`, `median_salary`, `interview_supported`, `coverage_questions`, `data_as_of`.
- `GET /api/market/roles/{family}` → stats, top companies, top skills, level split, source breakdown, city breakdown.
- `GET /api/market/roles/{family}/postings?city=&work_mode=&level=&page=` → paginated postings with apply links.
- `GET /api/market/skills/trending` → most requested skills over the last 30 days.
- `GET /api/market/status` (admin) → last run per source, counts, errors.
- `POST /api/admin/market/refresh` (admin) → enqueue a run; returns run id. Never runs inline.
- `POST /api/interview/start-for-role` accepts `role_family_id`. `GET /api/jobs` returns role families (legacy fictional jobs excluded).
All list endpoints: cached 5 min, indexed, paginated, p95 < 300 ms.

## 8. Frontend
- **Role selection page:** list real role families with a demand badge ("1,240 open postings in India"), city filter, fresher/mid/senior filter, search (reuse the Trie over aliases). Unsupported roles show data and a disabled "Mock interview coming soon" state.
- **Role detail:** demand number, trend (once ≥ 2 weeks of history exist), top skills, top hiring companies, sample postings with "Apply" links (opens the source site), and **Take mock interview** that carries the role into screening.
- **Skill gap:** compare the candidate's resume skills to the role's top requested skills (real data) and feed it into the existing roadmap.
- **Labels:** "Open postings" and "Vacancies stated in posting"; footers "Source: Adzuna, Jooble… updated {time}". Naukri/LinkedIn/Internshala/Wellfound remain as search links.
- Empty/error states: if the data is stale or a source is down, say so; do not show zeros as if they were real.

## 9. Acceptance criteria
- [ ] ≥ 80% of ingested India tech postings are mapped (the rest are unmapped, not forced), with measured mapper precision ≥ 95%.
- [ ] No fictional company or role is selectable by a new session.
- [ ] Old reports and sessions still open.
- [ ] A user request never triggers an outbound job-API call (verify with a test that fails if `httpx` is called in the request path).
- [ ] Killing one source's network leaves the other sources and the UI unaffected; the failure is visible in `/api/market/status`.
- [ ] Every number on the market UI is traceable to a DB row; a test asserts `open_postings` equals the count of active postings, or the API's reported total, as labelled.
- [ ] Provider attribution and caching terms implemented as required.
- [ ] Load test: 100 concurrent users on market endpoints, p95 < 300 ms.
