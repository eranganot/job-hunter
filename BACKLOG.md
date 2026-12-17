# Job-Hunter — Backlog

_Rewritten 2026-10-25; re-validated 2026-11-05; **re-prioritised 2026-11-08 (board-first search next)** (`/api/health` on commit `7c2c4eb` + live route probes).
The order, detail and "done when" of every open item live in **`EXECUTION_PLAN_NEXT.md`** — this file is the index._

**Live tracker since 2026-12-14: Notion, page [Job Hunter HQ](https://app.notion.com/p/4361f2f7c7c38151b03af8782187808a)** - databases [Backlog](https://app.notion.com/p/4361f2f7c7c3813097d0e97e1343e292) (status, owner, score = 2xValue + 2xUrgency - Effort - Risk, plan steps as a checklist per item), Routines, Social & ads and Facebook groups. Change status there; this file keeps the detail behind each item. The Claude doc [Job Hunter — Backlog](https://claude.ai/artifact/De2bA2iHaZmuBTou4zxyoz) (the tracker 2026-11-26 to 2026-12-14) is frozen; a Monday.com trial in between was deleted.

Effort: **S** <½ day · **M** ~1–2 days · **L** multi-day.
Priority: **P0** security/correctness · **P1** reliability or launch-blocking · **P2** maintainability/launch polish · **P3** features.

## Next — in execution order (re-prioritised 2026-11-08 with the owner)

| # | Step | Item | Pri | Value | Effort | State (2026-11-08) |
|---|---|---|---|---|---|---|
| 1 | 16 | **Board-first search** (Step 1, part 2): search the job boards the app already knows (Comeet, Greenhouse, Lever, Ashby, SmartRecruiters, Workday, plus every board the careers-map learns) for the user's titles, so new jobs arrive with a direct link instead of being fixed later. Includes **resolve-before-show**: run the link lookups at intake, so a job reaches the swipe deck already direct where possible | P1 | High | M-L | **Done** (#71, 2026-11-08); source labels fixed #126 |
| 2 | 1 | **Direct-link target** | P1 | High | S | **Decided 2026-11-15: ~75%, good enough for now** (71.9% of open jobs direct after week 1, from 58.1%). Improving it further is tech debt, below |
| 3 | 17 | **LinkedIn-only jobs that cannot be resolved:** keep in the queue as today (badge + 5-point penalty) | P1 | High | S | **Decided 2026-11-15: keep as now** |
| 4 | 15 | Lever hCaptcha: does it block real submits? | P2 | Med | S-M | After #1 (The owner's order, 2026-11-08) |
| 5 | B1 | **Extension: Greenhouse education fields (School, Discipline) left empty** (Rubrik, 2026-12-01). Cause inferred, not yet proven: the extension reads at most 40 options per list (School has more), Discipline is a search box with no options until typed, and the answerer returned nothing for both without marking them unsure. Proposed fix: type the answer into long or empty lists and pick the match (as Location already does); mark any question left unanswered as unsure so the verdict reports it. Prove the cause first (trace the full option count and the typed matches). Note 2026-12-07: 0.11.6 sends Greenhouse lists whole up to 300 options (Country fix), so a School list that size now reaches the answerer in full. | P2 | Med | S | **Owner, 2026-12-01: next week** |

## Waiting on the owner (updated 2026-11-25)

| Item | Unblocks |
|---|---|
| Facebook group list with each group's rules (S7) | The groups tracker and the final group list per job family |
| Partner names for messages A-D (S8), by Sat 28 | Partner messages on Day 1-2 |
| Meta payment method + publish the campaign (S6), Fri 27 | Ads from Thu 3 Dec |
| Go/no-go, Mon 30 at 20:00 (E12) | Day 1 |
| Lawyer on referral terms 5, 6, 10 and the marketing opt-in (E16) | Referral programme (week 2) |
| Paddle account approval | Payments (sandbox first); not before product-market fit |

_Done since the last update: `APPLY_ENGINE_ENABLED=1` (admin only, 2026-11-09); the domain job-hunter.work bought and verified in Resend (2026-11-09)._

## After launch: from the product review of 24 Nov (owner's decisions 24-25 Nov)

| Item | Pri | When |
|---|---|---|
| **P8** Locations as areas (Tel Aviv area, Sharon, Center, Haifa and North, Jerusalem, South, Remote) instead of cities: onboarding, profile, search and saved locations | P2 | Week 1 |
| **B** Fetch the company job boards once for everyone (shared, refreshed every ~30 min); each search filters by title. Measured: 24-87 s of the first search | P2 | Week 1-2 |
| **Application funnel management** (owner, 2026-11-25): the user moves each job through the process after applying, every step from application to contract signed (Applied → Heard back → Screening → Interviews by round → Offer → Negotiation → Contract signed; Rejected / Withdrawn / No reply at any stage), with dates and notes per stage and a funnel view. Ties to "Did they get back to you?" and row 27 ("I got the job"). Stages to agree with the owner before building | P2 | Backlog |
| Passed tab lists the passed jobs with their description and "Back to my picks" (#16) | P3 | Backlog |
| A web address per screen in /app (#13); care with the back button in the installed app | P3 | Backlog |
| Suggested job titles at setup, beyond the ones read from the CV (#9) | P3 | Week 2-3 |
| Tailored CV in the user's own design, not Noa's clean layout (#5) | P3 | Backlog |
| Enforce the CSP (report-only since #212); decide on Cloudflare Insights first | P2 | After test week |
| **SEO 1** Hebrew landing page (`/he`) with `hreflang` both ways; the audience searches in Hebrew and the landing is English only (owner, 29 Nov) | P2 | Week 2-3 |
| **SEO 2** A public page per job family built from Noa's picks ("Product Manager jobs in Israel - picked this week"), refreshed weekly, in the sitemap: the searches a new site can win | P2 | Week 2-3 |
| **SEO 3** Titles and meta descriptions written for real searches (role + Israel, Hebrew and English) on the landing and the family pages | P3 | Week 2-3 |
| **SEO 4** Structured data (JSON-LD `Organization` + `WebApplication`: name, logo, what it is) for the brand result. Baseline 29 Nov: 7 pages indexed, sitemap read OK, 4 search clicks in 5 days | P3 | Week 2-3 |
| "Add job by link" and the link checker: refuse internal addresses (SSRF hardening; no user-driven path found in C13) | P2 | Week 2 |
| **Hebrew titles and locations, translated on save** (owner, 2026-12-08): a user who types "קופירייטר" or "פתח תקווה" gets them stored as "Copywriter" / "Petah Tikva" (onboarding, profile and preferences), so the search matches with no "please write it in English" email. Locations via the existing Israeli places list (`ingestion/il_places.py`), titles via one Gemini call at save; the user sees the English version before saving. Seen: 2 users in one day had their search match nothing (Avital, Matan), and the #293 email is the workaround | P2 | Week 3-4 |
| **Past roles outrank target roles in scoring** (found 2026-12-08; owner: on hold until it recurs more). Proven for one user: profile CFO + "Head of Finance", seniority executive; her VP Finance jobs scored 92-95 vs CFO 88-90, the fit reason citing her past VP Finance role. Cause: the scoring rubric gives the full title score to "the candidate's target roles, or their actual role from the CV" (`app.py` `_score_batch` prompt), and level is 20 of 100 points; "Head of X" also expands to "VP X" at the title filter (by design). A second user (titles include analyst roles, seniority senior) reported picks "for my past experience, not my current level" - likely the same cause, not confirmed. Fix ready to build: title score against target roles only, below-target level loses the level points; verify by rescoring the reporting user. Count further reports here | P2 | On hold - build if it recurs |
| **Change preferences by replying to Noa's email** (owner, 2026-12-08): "Copywriter", "part-time, Tel Aviv to Petah Tikva, 9k" sent as a reply updates the preferences, Noa confirms what she changed and offers to undo. Needs inbound mail (today noa@ only forwards to Gmail): a Cloudflare Email Worker posting to the app, a check that the sender is the account's address, one Gemini call mapping the text to preference fields, a confirmation email. 3 users replied this way on 2026-12-07/08 (Avital, Jonathan, Matan). **Effort L** (inbound pipeline + sender check + mapping + tests); a cheap step first: an automatic reply to any reply with the one-tap preferences link (S) | P3 | Backlog (after week 4; the S step can go in week 2) |
| **Tell Noa why you passed: "Don't show me..." rules** (Simone 2026-12-17; not the first user to say "Not a good fit" is not enough): on Pass, free text or "Don't show me roles like this" ("no Product Marketing", "no Field Marketing with 40%+ travel"). Noa turns it into a standing rule shown in Preferences (removable) and applied to every search: title rules before scoring, softer ones (travel %, domain) in the scoring prompt. Today's reasons (`App.tsx`): Not a good fit / Wrong seniority / Wrong location / Already applied / Bad company. Related: "Too far from home" reason, Passed tab, pass-reason analytics | P1 | Week 3 |
| **Show what the CV is missing on each job** (user Oleg, 2026-12-16): under "Why Noa picked this", a short list of the posting's explicit requirements the CV does not cover (e.g. "5 years Kubernetes - not in your CV"), marked so it stands out, kept apart from nice-to-haves. The scoring call already reads the full description (#297) and the CV, so it returns `gaps` alongside `why_fits`; one new column, shown on the card and the job page. Watch: a gap must be a requirement the posting states, never invented | P2 | Week 3-4 |
| **Distance radius for locations** (user Oleg, 2026-12-16): "within N km of home" like other job sites, on top of today's list of cities. Needs a home location in preferences, coordinates for each job's city (the Israeli places list `ingestion/il_places.py` can carry them), and the location check in `ingestion/relevance.py` accepting jobs inside the radius. **Effort L**; more useful once supply outside Tel Aviv grows | P3 | Backlog |

## Steps — status

| Step | Item | Pri | State (2026-11-08) |
|---|---|---|---|
| 1 | Direct company links | P1 | 1a-1d, Workday, web search after each search (#30s), **careers-map** (#68: 2 of 30 hard jobs resolved free). Remaining: #1-#3 above |
| 2 | Link checker | P1 | **Done** (2a/2b, #7, #8) |
| 4 | Plans, quotas, entitlements (Phase 5) | P1 | **Done** (#19-#21) |
| 5 | Email verification + password reset | P1 | **Done** (#91); left: confirm both mails reach a non-admin inbox |
| 6 | Legal + data export / deletion + history hiding | P1 | **Done** (#22, #23, Terms/Privacy 2026-11-11); lawyer review before paid plans |
| 7 | Broad-exception audit | P1 | **Done** (#24); ratchet keeps it |
| 8 | Un-park auto-apply + apply-flow UX | P2 | **Done except the switch** (#52-#61, #67): first real submit 2026-11-08; questions, security codes, notifications, per-system rates; every user's choice |
| 9 | Delete legacy HTML | P2 | **Done** (#25) |
| 10 | Domain + landing + funnel | P2 | **Done** (job-hunter.work on Cloudflare + Railway, landing + funnel this PR) |
| 11 | Payments (Paddle sandbox) | P2 | Blocked: Paddle account |
| 12 | Feedback-loop metrics | P2 | **Done** (Admin → Learning check) |
| 13 | Salary at pass time | P3 | **Done** (m0020) |
| 14 | Job-tailored CV | P3 | **Done** (#62-#66): fact-checked, every CV role guaranteed, editable, user picks which CV is sent; cover letters from the full CV (#63) |

## Done since 2026-10-25
- **Step 0 — housekeeping** (#2, #6): PR shipping, `scripts/smoke.py`, Sentry on in production (`error_reporting: on`).
- **Step 3 — Big-Tech sources** (#11, #14): Google, Apple, Microsoft restored with per-source health; **Meta removed** (robots.txt prohibits automated collection; it had reported `ok, 0` every run).

## Running cost at scale (owner, 2026-11-16) — not scheduled

Measured on production from the `llm_usage` ledger, at Google's list price: Gemini is about **$2 a day for 6-7 accounts searched daily = ~$0.30 per user per day, $9-10 per user per month**; 94% of it is scoring search results (`search_scoring`), and about two thirds of the bill is output tokens. Hosting (~$18/month for this project) and the paid job sources ($0 inside their free allowances) do not grow with users at this size. At the campaign's 100 users that is ~$950/month of Gemini. Each idea is to be measured on production before it is relied on; the saving figures are estimates until then.

| # | Idea | Why it should help | Effort | Risk / what to check |
|---|---|---|---|---|
| C1 | **Pause the daily search for users who stopped coming back** (no approve/pass in N days; resume on the next visit; Noa says so) | Only 3 of the 6-9 accounts searched daily made a decision in the last 30 days - the rest is spend nobody sees. Close to GTM row 26 ("pause or keep going?"), but automatic | S-M | A returning user must get picks quickly; pick N with the day-7 return number |
| C2 | **Gemini batch mode for the scheduled scoring** | Half price (2.5 Flash batch: $0.15 in / $1.25 out per 1M); the daily search is scheduled, so a slower answer is fine | M | Batch is asynchronous (up to 24 h): the first search after sign-up and user-pressed searches stay on the live API |
| C3 | **Score with 2.5 Flash-Lite** ($0.10 in / $0.40 out per 1M) | ~3x cheaper input, ~6x cheaper output | S to switch, M to prove | Pick quality: score the same day's results with both models and compare the kept set and the approve rate before switching |
| C4 | **Shorter scoring output** - e.g. write "why it fits" only for jobs that are kept, drop per-job prose for rejects | Output is ~2/3 of the bill | S-M | "Why Noa picked this" must stay as good on kept jobs |
| C5 | **Score a posting once per CV profile, not once per user per day** - cache by (job, profile hash) so repeat sightings cost nothing | The same boards are re-read daily (10,992 postings read in one run on 2026-11-16) | M | Cache invalidation when the CV or titles change |

Together these could plausibly bring a user to about $1-2 a month. Order suggested: C1 (no quality risk), C4, C2, then C3 behind a measured comparison. The number to watch is Admin → Today → Running cost per active user.

## Tech debt

| Item | Why it matters | Where to start |
|---|---|---|
| **Raise the direct-link share past ~75%** (owner, 2026-11-15: good enough for now, improve later) | Every job without a direct link is one the apply engine cannot submit and the user has to chase on LinkedIn. Week 1: 71.9% of open jobs direct; the remaining ~28% are mostly LinkedIn-only listings from small Israeli companies (498 of 581 non-direct) | (1) Read the now-true by-source split (#126) after a week to see which source brings the non-direct jobs. (2) Grow the board list the board-first search knows (learned companies: 172). (3) Better company-name matching in the resolver - its dry run hit 1 of 36 (2.8%), with 14 not reached in time. (4) Unresolvable LinkedIn-only jobs stay in the queue (owner, 2026-11-15) |

## New ideas — not scheduled (owner, 2026-11-15)

Not prioritised yet. **LinkedIn limits, checked 2026-11-15:** an outside app gets only name, headline, photo and email through "Sign in with LinkedIn" (OpenID Connect). Work history, skills and connections need LinkedIn partner approval, which a small app should not plan on. Scraping LinkedIn breaks its terms and risks the user's account; the owner already decided against a LinkedIn scraper (2026-11-09). So everything below uses the member's own LinkedIn data export (Settings → Data privacy → Get a copy of your data) or deep links that the user opens on LinkedIn.

| # | Idea | What we can build | Limits and open questions |
|---|---|---|---|
| A | **Connect the profile to the user's LinkedIn** | "Sign in with LinkedIn" next to Google; import work history and skills from the LinkedIn export (`Positions.csv`, `Skills.csv`, `Profile.csv`) to fill the Profile page and feed CV tailoring and scoring | No live sync: the user re-uploads the export to refresh. Privacy Policy gains LinkedIn as a sign-in provider |
| B | **People you know at each job's company** | Import `Connections.csv` (1st-degree: name, profile link, current company, title, connected-on). Match to every job's company: "You know 2 people at Finout". Show it on the job card, add it to the score, and offer a "Draft a referral message" button. For **2nd-degree**: a "Find people I know at <company>" button that opens LinkedIn's own search filtered to that company and the user's 1st and 2nd connections | 2nd-degree cannot be automated (not in the export, no permitted API). Company names need matching across spellings (the resolver's matching helps). The export goes stale. **Connections' details are third-party personal data**: kept private to the user, never shown to others, listed in the Privacy Policy, deleted with the account |
| C | **Community: users help each other with referrals** (first idea, the owner is developing it) | Users opt in to being a referrer at their company. A job seeker sees "a Job Hunter member works at this company and refers" on matching jobs and can send a referral request through the app. Optional feed of open roles at members' companies, and of requests waiting for you | To define with the owner: what a referrer sees about a candidate and what the candidate shares (consent, both sides opt in); abuse and spam limits; whether referral bonuses matter; the cold start (works only with members at many companies, so it needs the user base first); Terms and Privacy updates (data shared between users) |

## WhatsApp Business API: backlog (owner, 2026-11-23)

**Not scheduled.** The owner chose Telegram first and hid WhatsApp from the app. The full plan, costs and risks are in the doc [Job Hunter: WhatsApp Business API + Telegram bot implementation plan](https://claude.ai/artifact/W5zPRbE7uH1NDQ9T8Vye9v) (2026-11-23).

| What | Detail |
|---|---|
| Design | One Job Hunter-owned number on **Meta's Cloud API** (not Twilio: +$0.005 a message in and out), in the existing Meta business portfolio. A user connects by sending `CONNECT-<code>` from their own phone (`wa.me` link), which proves the number and records consent; STOP/PAUSE always work |
| Build | Plan PRs 3-6: webhook with `X-Hub-Signature-256` check, templates, Connect button, admin broadcast with a cost preview, removal of the per-user Twilio fields and the sandbox sender `+14155238886` |
| Owner steps first | A phone number not on WhatsApp; WhatsApp account + display name in Meta's WhatsApp Manager; 4 templates approved; business verification (optional below 250 users a day) |
| Cost (Israel, Meta rates from 2026-10-01) | Marketing $0.0353, utility/service $0.0053 per delivered message. Meta treats saved-search style alerts as marketing, so daily picks are about $1.21 per connected user a month (weekly digest about $0.29) |
| Main risks | Number restricted after user reports; daily picks billed as marketing and frequency-capped; general-purpose AI chat banned on WhatsApp since 2026-01-15 (notifications and fixed commands only); Israeli anti-spam consent rules |
| State today | Hidden (2026-11-23): Settings no longer offers WhatsApp, `/api/save-notifications` refuses it, and profiles that already hold it are skipped quietly (`WHATSAPP_AVAILABLE = False` in `app.py`) |

## Parked

| Item | Why parked |
|---|---|
| Replace stdlib `http.server` (old #14) | Not worth it at current scale; the Postgres half is done |
| Android APK (Capacitor) | `/app` is already an installable PWA with web push; revisit with the Play Store |
| SecretJobs source | Adapter built; needs the owner's logged-in feed request + 3 Railway variables. **Its ingest hook `/api/sync/jobs` is unreachable key-only** (behind the session gate; relay.py never matched it) - redesign before un-parking (STATUS 2026-11-05) |

## Decisions of record (2026-10-25)
- Payments provider: **Paddle** (Stripe does not onboard Israeli entities without a US company).
- Every change ships as a PR, smoke-tested before merge (`scripts/smoke.py --boot-local`) and after (`--skip-local --expect-commit <sha>` against production).

## Shipped from the June audit
Secure session cookie (#1) · constant-time password check (#2) · login/register/search rate limits (#3) · notification
credentials encrypted at rest (#4) · CORS scoped (#5) · `.gitattributes` (#6) · `log.py` logging (#7) · apply-engine
tests (#9) · route + tenant-isolation tests (#10) · expired-session cleanup (#11) · blocklist wired (#12) · versioned
migrations (#15) · learned-preferences panel (#16) · feedback recency decay (#18).
