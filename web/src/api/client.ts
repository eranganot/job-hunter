// Thin API client for the existing Job Hunter backend.
// Same-origin: cookies (session) are sent automatically with credentials:"include".
// On 401 we bounce to the existing /login page — phone and web share the session.

const BASE = ""; // same origin

export type ApiJob = {
  id: number;
  title: string;
  company: string;
  location: string;
  url?: string | null;
  description?: string | null;
  full_description?: string | null;
  why_relevant?: string | null;
  source?: string | null;
  found_date?: string | null;
  work_setup?: string | null;
  status: string;
  match_score?: number | null;
  candidate_score?: number | null;
  url_verified?: number | null;
  // Demotion from the user's own pass history, 0-60. The API already sorts by
  // (match_score - feedback_penalty); the PWA dropped both fields on the floor
  // and then re-sorted by the raw score, undoing it. See SCORING.md §4.
  feedback_penalty?: number | null;
  feedback_reason?: string | null;
  // Step 1 of EXECUTION_PLAN_NEXT.md. link_type: direct_ats | company | board |
  // aggregator | redirect | none (null = not examined yet). source_url: the
  // board URL the job was found at, when url was replaced by the company's
  // own posting. link_penalty: 5 when we looked and found no direct link.
  link_type?: string | null;
  source_url?: string | null;
  link_penalty?: number | null;
  apply_route?: string | null;
  ext_system?: boolean;
  apply_status?: string | null;
  // Where the application got to AFTER it was sent. A separate column from
  // apply_status on purpose: one records that we submitted, the other what
  // came back. /api/set-stage used to write apply_status and destroy the first.
  stage?: string | null;
  // engine | manual | bulk | no_url | null. 'bulk' means a one-off cleanup
  // marked it applied without applying to anything; see migration 9.
  applied_via?: string | null;
  apply_confirmation?: string | null;
  apply_error?: string | null;
  apply_failure_type?: string | null;
  apply_prepared?: string | null;
  // JSON list of {key,label,type,options,draft}: the required questions an
  // application is held on (apply_status 'needs_answers', 2026-11-07).
  apply_questions?: string | null;
  applied_date?: string | null;
  cover_letter?: string | null;
  status_check?: string | null;
  status_checked_date?: string | null;
};

export interface FormQuestion { key: string; label: string; type: string; options: string[]; draft?: string | string[] }

export type UiJob = {
  id: number;
  title: string;
  company: string;
  location: string;
  url: string;
  source: string;
  description: string;
  whyFits: string;
  matchScore: number | null;
  candidateScore: number | null;
  /** 0-60, from the user's own pass history. The effective rank is
   *  matchScore - feedbackPenalty; see SCORING.md. */
  feedbackPenalty: number;
  feedbackReason: string;
  /** "" until examined; otherwise links.classify() of the job's url. */
  linkType: string;
  /** Where it was found, when url now points at the company's own posting. */
  sourceUrl: string;
  /** 5 when no direct link was found; part of the effective rank. */
  linkPenalty: number;
  /** apply_engine.apply_route(url): auto | prepare | site | account | board | none. */
  applyRoute: string;
  /** B1.3: Comeet, Lever, SmartRecruiters or Greenhouse - the extension fills it. */
  extSystem: boolean;
  verified: boolean;
  timeAgo: string;
  /** onsite | hybrid | remote, or "" when the posting does not say (worksetup.py). */
  workSetup: string;
  status: string;
  applyStatus: string | null;
  /** screening | interviewing | offer | rejected, or "" */
  stage: string;
  /** engine | manual | bulk | no_url, or "" */
  appliedVia: string;
  applyConfirmation: string;
  applyError: string;
  applyFailureType: string;
  /** What the app filled into a form it could not send (Lever's human check). */
  applyPrepared: { label: string; value: string }[];
  applyQuestions: FormQuestion[];
  foundDate: string | null;
  coverLetter: string;
  /** 'open' | 'closed' | '' - the last manual "is this still open?" check */
  statusCheck: string;
  statusCheckedDate: string;
};

export type Me = {
  id: number;
  // posthog-js settings for /app ({} = off / test account): web/src/lib/analytics.ts.
  analytics?: { key?: string; host?: string; distinct_id?: string; internal?: boolean };
  name: string;
  email: string;
  // "google" = signed up with Google: no password of their own until they set one.
  auth_provider?: string | null;
  // Setup ended and the first search has not finished (app.py /api/me).
  first_search_running?: boolean;
  needs_cv_or_title?: boolean;   // A1: setup ended with no CV and no job title
  first_search_stage?: "queued" | "collect" | "score" | "check" | "save" | null;
  daily_picks?: { cap: number; today: number } | null;
  role?: string;
  is_admin?: boolean;
  // Step 5: false until the user opens the link we mailed.
  email_verified?: boolean;
  // Said yes to offers and news by email (marketing.py); false = no.
  marketing_opt_in?: boolean;
  // The product-fit question's round due now ("d14" | "d30"), or null (fitsurvey.py).
  fit_survey_due?: string | null;
  cv_path?: string | null;
  cv_filename?: string | null;
  cv_uploaded_date?: string | null;
  cv_optimizer_date?: string | null;
  cv_analyzed?: number | null;
  // Set once the setup flow is finished; `dismissed` is the user saying "never
  // ask again". Both come straight from user_profiles via /api/me.
  onboarding_complete?: number | null;
  onboarding_dismissed?: number | null;
  job_titles?: string | string[] | null;
  job_types?: string | string[] | null;
  /** onsite / hybrid / remote chosen; [] = any (2026-12-12). */
  work_setups?: string | string[] | null;
  keywords?: string | string[] | null;
  locations?: string | string[] | null;
  linkedin_url?: string | null;
  // 'free' | 'premium' | 'expert'. The UI must ask the server rather than
  // infer entitlement, or the two disagree about who may do what.
  plan?: string | null;
  // Phase 5: what the plan includes and how much of it is used. The server
  // enforces every limit; these only let the screens say so before a click.
  plan_info?: PlanInfo;
  usage?: Record<string, { used: number; limit: number | null; period: "day" | "month" }>;
  auto_apply_enabled?: number | null;
  phone?: string | null;
  sponsorship_local?: string | null;
  sponsorship_abroad?: string | null;
  email_address?: string | null;
  schedule_frequency?: string | null;
  search_hour?: number | null;
  apply_hour?: number | null;
  // 0=Monday..6=Sunday, matching Python's datetime.weekday() - the scheduler
  // compares these columns against it directly (app.py:597).
  search_day_of_week?: number | null;
  apply_day_of_week?: number | null;
  notification_channel?: string | null;
};

export type PlanInfo = {
  /** 'free' | 'premium' | 'expert' | 'admin' - the row of the matrix that applies */
  tier: string;
  plan: string;
  label: string;
  /** UTC 'YYYY-MM-DD HH:MM:SS' a promotion ends, or null for a permanent plan */
  plan_until: string | null;
  plan_after: string | null;
  plan_source: string | null;
  days_left: number | null;
  /** plans.py row; null = unlimited */
  limits: Record<string, any>;
};

export type LockedMatches = {
  /** how many matches the plan is hiding - never their content */
  count: number;
  latest_search: { batch: number; count: number } | null;
  matches_per_search: number | null;
  plan: string;
};

export type CvOptimizerResult = {
  score?: number;
  score_label?: string;
  summary?: string;
  strengths?: string[];
  improvements?: { title: string; detail: string }[];
  ats_notes?: string[];
  analyzed_date?: string;
  cached?: boolean;
  error?: string;
};

export type ValidateLinksResult = {
  checked: number;
  removed: number;
  alive: number;
  unknown: number;
  removed_items: { title: string; company: string }[];
};

export type Stats = {
  new: number;
  approved: number;
  applied: number;
  rejected: number;
  deferred?: number;
  total: number;
  // status='applied' was written by four unrelated things and status='rejected'
  // by two, so every rate computed from them measured something nobody had
  // defined. These split them; see migration 9. Optional because a box running
  // an older build will not send them.
  applied_engine?: number;
  applied_manual?: number;
  applied_bulk?: number;
  applied_no_url?: number;
  applied_unknown?: number;
  passed_by_user?: number;
  passed_by_system?: number;
  passed_unknown?: number;
  // Aged out of the review queue after 3 days. Was in `total` and in no
  // bucket - counted as found, visible nowhere.
  expired?: number;
  rejected_archived?: number;
};

export type Activity = {
  id: number;
  event_type: string;
  details: string;
  created_date: string;
};

class HttpError extends Error {
  status: number;
  constructor(status: number, msg: string) {
    super(msg);
    this.status = status;
  }
}

async function request<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const res = await fetch(BASE + path, {
    method,
    credentials: "include",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  // Backend may answer unauthenticated requests with either a 401 or a
  // 302 redirect to /login (fetch follows it transparently). Handle both.
  if (res.status === 401 || (res.redirected && /\/login/.test(res.url))) {
    window.location.href = "/login";
    throw new HttpError(401, "Not authenticated");
  }
  if (!res.ok) {
    let detail = `Request failed: ${res.status}`;
    try { const j = await res.clone().json(); if (j && j.error) detail = j.error; } catch { /* non-json */ }
    throw new HttpError(res.status, detail);
  }
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) return (await res.json()) as T;
  return undefined as unknown as T;
}

export const api = {
  me: () => request<Me>("/api/me"),
  resendVerification: () => request<{ success: boolean; sent_to: string }>("/api/auth/resend-verification", "POST", {}),
  stats: () => request<Stats>("/api/stats"),
  activity: () => request<Activity[]>("/api/activity"),
  jobs: (status: string, sort = "match") =>
    request<ApiJob[]>(`/api/jobs?status=${encodeURIComponent(status)}&sort=${sort}`),
  approve: (id: number) => request(`/api/jobs/${id}/approve`, "POST", {}),
  reject: (id: number, reason: string) =>
    request(`/api/jobs/${id}/reject`, "POST", { reason }),
  applyNow: (id: number) => request(`/api/jobs/${id}/apply-now`, "POST", {}),
  applySelected: (ids: number[]) => request<{ started: number; skipped: number; max: number }>(`/api/jobs/apply-selected`, "POST", { ids }),
  markApplied: (id: number) => request(`/api/jobs/${id}/applied`, "POST", { notes: "Marked applied manually" }),
  /** B1.3: a one-time code that connects the browser extension to this account. */
  deviceCode: () => request<{ code: string; minutes: number }>("/api/device/code", "GET"),
  /** B1 trial: every application the extension filled, its verdict and the owner's mark. */
  trial: () => request<TrialData>("/api/device/trial", "GET"),
  markTrial: (id: number, mark: "right" | "wrong", note = "") => request(`/api/device/trial/${id}`, "POST", { mark, note }),
  later: (id: number) => request(`/api/jobs/${id}/later`, "POST", {}),
  // Puts a job back in the review queue and clears every apply field. Also the
  // way to undo a bulk-marked "applied" that was never applied to.
  restore: (id: number) => request<{ success?: boolean }>(`/api/jobs/${id}/restore`, "POST", {}),
  runSearch: () => request("/api/run-search", "POST", {}),
  // Puts every applied_via='bulk' job back in the review queue. Scoped to that
  // origin in SQL, so a real application can never be caught by it.
  restoreBulkMarked: () =>
    request<{ success?: boolean; restored?: number }>("/api/jobs/restore-bulk-marked", "POST", {}),
  // "Is this posting still open?" Flags the job; never deletes it - only the
  // overnight sweeper is allowed to retire a dead link.
  checkStatus: (id: number) =>
    request<{ open?: boolean; message?: string; error?: string }>(
      `/api/jobs/${id}/check-status`, "POST", {}),
  // Step 14: the CV rewritten for one job, checked against the original.
  tailoredCv: (id: number) => request<Record<string, any>>(`/api/jobs/${id}/tailored-cv`),
  tailorCv: (id: number) => request<Record<string, any>>(`/api/jobs/${id}/tailored-cv`, "POST", {}),
  saveTailoredCv: (id: number, cv: Record<string, any>) =>
    request<Record<string, any>>(`/api/jobs/${id}/tailored-cv`, "POST", { action: "save", cv }),
  useCv: (id: number, use: "tailored" | "original") =>
    request<Record<string, any>>(`/api/jobs/${id}/tailored-cv`, "POST", { action: "use", use }),
  coverLetter: (id: number, action: "generate" | "save", letter?: string) =>
    request<{ letter?: string; success?: boolean; error?: string; notes?: string[] }>(
      `/api/jobs/${id}/cover-letter`, "POST", letter === undefined ? { action } : { action, letter }),
  setStage: (id: number, stage: string) =>
    request<{ ok?: boolean; error?: string }>("/api/set-stage", "POST", { id, stage }),
  bulk: (action: "approve" | "reject", ids: number[]) =>
    request<{ success?: boolean; updated?: number }>("/api/jobs/bulk", "POST", { action, ids }),
  runApply: () => request<{ started?: boolean; status?: string; error?: string }>(
    "/api/run-apply", "POST", {}),

  // Reads a CV and fills the profile from it (titles, keywords, locations).
  // NOT cvOptimizer, which scores a CV and changes nothing - this is the one a
  // new user needs, and /app had no way to call it.
  analyzeCv: () => request<{
    summary?: string; job_titles?: string[]; keywords?: string[];
    locations?: string[]; seniority?: string; experience_years?: number;
    profile_filled?: string[]; error?: string;
  }>("/api/analyze-cv", "POST", {}),

  dismissOnboarding: () => request("/api/dismiss-onboarding", "POST", {}),

  // Emails the signed-in user their own reset link (forgot it, or Google sign-up).
  passwordLink: () =>
    request<{ success: boolean; error?: string; email?: string }>("/api/password-link", "POST", {}),

  changePassword: (current_password: string, new_password: string) =>
    request<{ success: boolean; error?: string; signed_out_other_sessions?: boolean }>(
      "/api/change-password", "POST", { current_password, new_password }),

  // The configured channel (Telegram / WhatsApp / email), not web push.
  testNotification: (channel: string) =>
    request<{ success?: boolean; error?: string; detail?: string }>(
      "/api/test-notification", "POST", { channel }),
  cvOptimizerCached: () => request<CvOptimizerResult>("/api/cv-optimizer-analyze"),
  cvOptimizer: () => request<CvOptimizerResult>("/api/cv-optimizer-analyze", "POST", {}),
  validateLinks: () => request<ValidateLinksResult>("/api/validate-links", "POST", {}),
  learned: () => request<{ pass_reasons: { reason: string; count: number }[]; blocklist: string[]; patterns: { id: number; company: string; title: string; notes: string; created_date: string }[] }>("/api/learned"),
  blockCompany: (company: string) => request("/api/blocklist", "POST", { company }),
  unblockCompany: (company: string) => request("/api/blocklist/remove", "POST", { company }),
  forgetPattern: (id: number) => request("/api/patterns/forget", "POST", { id }),
  pushPublicKey: () => request<{ publicKey: string }>("/api/push/public-key"),
  pushSubscribe: (sub: any) => request("/api/push/subscribe", "POST", { subscription: sub }),
  pushTest: () => request("/api/push/test", "POST", {}),
  saveProfile: (body: Record<string, unknown>) =>
    request("/api/save-profile", "POST", body),
  saveSchedule: (body: Record<string, unknown>) =>
    request("/api/save-schedule", "POST", body),
  answerFitSurvey: (round: string, answer: string, comment: string) =>
    request<{ success: boolean }>("/api/fit-survey", "POST", { round, answer, comment }),
  saveMarketing: (on: boolean) =>
    request<{ success: boolean; marketing_opt_in: boolean }>("/api/settings/marketing", "POST", { on }),
  saveNotifications: (body: Record<string, unknown>) =>
    request("/api/save-notifications", "POST", body),
  // Job Hunter's own Telegram bot (telegrambot.py): a one-time t.me link, then
  // poll until the user has tapped Start.
  telegramConnect: () => request<{ url: string; expires_minutes: number }>("/api/telegram/connect", "POST", {}),
  telegramStatus: () => request<{ connected: boolean; own_bot: boolean; available: boolean }>("/api/telegram/status"),
  telegramDisconnect: () => request<{ ok: boolean }>("/api/telegram/disconnect", "POST", {}),
  adminQueueStats: () => request<{ new: number; approved: number; applied: number; rejected: number; manual_required: number; dead_links: number }>("/api/admin/queue-stats"),
  adminClearAttempted: () => request<{ cleared: number }>("/api/admin/clear-attempted", "POST", {}),
  adminClearApplied: () => request<{ deleted: number }>("/api/admin/clear-applied", "POST", {}),
  adminRescore: () => request<{ rescored?: number; message?: string }>("/api/admin/rescore", "POST", {}),
  adminDedup: () => request<{ removed: number }>("/api/admin/dedup"),
  adminUsers: () => request<any[]>("/api/admin/users"),
  adminTestAccount: () => request<{ exists: boolean; email: string; created?: string; onboarding_complete?: boolean; jobs?: number }>("/api/admin/test-account"),
  adminLifecycleTest: () => request<{ sent: string[]; errors: string[]; noa_from_set: boolean; eran_from_set: boolean; enabled: boolean }>("/api/admin/lifecycle-test", "POST", {}),
  adminResetTestAccount: () => request<{ success: boolean; email: string; password: string }>("/api/admin/test-account/reset", "POST", {}),
  adminNoasPicks: (days = 7, shift = 0, group = "") => request<{
    group?: string; days: number; considered: number; min_roles: number; list_max: number;
    families: {
      key: string; label: string; label_he: string; found: number; listed: number; headline_en: string; headline_he: string; instagram: string;
      roles: { title: string; company: string; url: string }[];
      posts: { voice: "page" | "personal"; lang: "he" | "en"; version: string; text: string }[];
    }[];
    too_few: { key: string; count: number }[];
    skipped: Record<string, number>;
  }>(`/api/admin/noas-picks?days=${days}&shift=${shift}${group ? `&group=${encodeURIComponent(group)}` : ""}`),
  adminSupply: (days = 14) => request<{
    days: { day: string; families: Record<string, { found: number; postable: number }> }[];
    families: { key: string; label: string }[];
    probes: { key: string; family: string; email: string; titles: string[]; exists: boolean; active?: boolean; last_search?: string | null; jobs?: number }[];
    until: string; search_hour: number; min_roles: number;
  }>(`/api/admin/supply?days=${days}`),
  adminKpis: () => request<any>(`/api/admin/kpis`),
  adminSources: (days = 30) => request<any>(`/api/admin/sources?days=${days}`),
  adminRunningCost: (days = 30) => request<any>(`/api/admin/running-cost?days=${days}`),
  adminFunnel: (days = 30) => request<{ days: number; steps: { step: string; users: number }[] }>(`/api/admin/funnel?days=${days}`),
  adminSetPlan: (id: number, plan: string, days: number | null, after = "free") =>
    request<{ success: boolean; plan: string; plan_until: string | null; locked: number }>(
      `/api/admin/users/${id}/plan`, "POST", { plan, days, after }),
  lockedMatches: () => request<LockedMatches>("/api/jobs/locked"),
  contactSupport: (message: string, subject = "") =>
    request<{ success: boolean }>("/api/support", "POST", { message, subject }),
  deleteAccount: (confirm_email: string) =>
    request<{ success: boolean; delete_after: string; grace_days: number }>("/api/account/delete", "POST", { confirm_email }),
  // Returns the NEW state, so the row renders what is rather than what it
  // guessed. 400 with code "cannot_disable_self" if you aim it at yourself.
  adminResumeSearch: (id: number) =>
    request<{ success?: boolean; resumed?: boolean }>(`/api/admin/users/${id}/resume-search`, "POST", {}),
  adminToggleUser: (id: number) =>
    request<{ success?: boolean; is_active?: number; error?: string; code?: string }>(
      `/api/admin/users/${id}/toggle`, "POST", {}),
  // Read-only diagnosis of the apply runtime. Submits nothing.
  adminApplySelftest: () => request<Record<string, any>>("/api/admin/apply-selftest"),
  // Step 8.2: one supervised submit. No job id lists candidates; a job id alone
  // is a DRY RUN (resolves the target, checks CV and applicant, submits
  // nothing); live=true submits that ONE job past the kill switch.
  adminApplyCandidates: () =>
    request<{ jobs: { id: number; status: string; title: string; company: string; url: string; direct_ats: boolean;
                kind: "submittable" | "account_needed" | "job_board" }[] }>(
      "/api/admin/apply-test"),
  // Step 1a: the open queue's links, and how many the resolver could fix.
  // Read-only; up to ~60 s for sample=50.
  adminLinkReport: (scope: "me" | "all" = "all", sample = 50) =>
    request<Record<string, any>>(`/api/admin/link-report?scope=${scope}&sample=${sample}`),
  // Step 1c option 3 trial: Gemini + Google Search for up to n board jobs,
  // every link verified on the page; writes nothing. ~1 cent for 30 (2026-11-07).
  adminLinkSearchTrial: (n = 30) =>
    request<Record<string, any>>(`/api/admin/link-search-trial?scope=all&n=${n}`),
  // Step 12: approval and apply rates by demotion, demotion reason and AI score.
  adminLearningReport: (scope: "me" | "all" = "me") =>
    request<Record<string, any>>(`/api/admin/learning-report?scope=${scope}`),
  // Standing answers for application forms: minimum salary (gross / month) and notice period.
  applicationAnswers: () =>
    request<{ salary_expectation_min: number | null; salary_expectation_currency: string; notice_period_days: number; standing_notes?: string }>("/api/application-answers"),
  // Standing instructions the form answerer follows on every application (plain English, max 3,000 chars).
  saveApplicationInstructions: (standing_notes: string) =>
    request<any>("/api/application-answers", "POST", { standing_notes }),
  saveApplicationAnswers: (body: { salary_expectation_min: number | null; salary_expectation_currency: string; notice_period_days: number }) =>
    request<any>("/api/application-answers", "POST", body),
  // Answers to the questions an application is held on; saved for reuse.
  answerQuestions: (jobId: number | string, answers: { key: string; label: string; answer: string | string[] }[]) =>
    request<{ success: boolean; saved: number }>(`/api/jobs/${jobId}/answers`, "POST", { answers }),
  // A supervised live apply runs in the background; poll it, and hand over the
  // security code a site emails after Submit (Greenhouse).
  // Notification check (2026-11-08): what can reach the admin, and a real send on every channel.
  // Step 8.3: engine success rate per application system.
  adminApplyRates: (scope: "all" | "me" = "all") => request<Record<string, any>>(`/api/admin/apply-rates?scope=${scope}`),
  adminNotifyStatus: () => request<Record<string, any>>("/api/admin/notify-check"),
  adminNotifyCheck: () => request<Record<string, any>>("/api/admin/notify-check", "POST", {}),
  // Applications paused on a security code the site emailed the user.
  applyRunsWaiting: () => request<{ waiting: { run_id: string; job_id: number; title: string; company: string; code_seconds_left: number }[] }>("/api/apply-runs/waiting"),
  applyRunCode: (runId: string, code: string) =>
    request<Record<string, any>>("/api/apply-runs/code", "POST", { run_id: runId, code }),
  adminApplyRun: (runId: string) =>
    request<Record<string, any>>(`/api/admin/apply-run?id=${encodeURIComponent(runId)}`),
  adminApplyCode: (runId: string, code: string) =>
    request<Record<string, any>>("/api/admin/apply-run/code", "POST", { run_id: runId, code }),
  adminApplyTest: (jobId: number, live = false) =>
    request<Record<string, any>>(`/api/admin/apply-test?job_id=${jobId}${live ? "&mode=live" : ""}`),
};

import { timeAgo } from "../lib/format";

export function toUiJob(j: ApiJob): UiJob {
  return {
    id: j.id,
    title: j.title || "Untitled role",
    company: j.company || "Unknown company",
    location: j.location || "",
    url: j.url || "",
    source: j.source || "",
    description: j.full_description || j.description || "",
    whyFits: j.why_relevant || "",
    matchScore: j.match_score ?? null,
    candidateScore: j.candidate_score ?? null,
    feedbackPenalty: j.feedback_penalty ?? 0,
    feedbackReason: j.feedback_reason || "",
    linkType: j.link_type || "",
    sourceUrl: j.source_url || "",
    linkPenalty: j.link_penalty ?? 0,
    applyRoute: j.apply_route || "",
    extSystem: !!j.ext_system,
    verified: j.url_verified === 1,
    timeAgo: timeAgo(j.found_date),
    workSetup: j.work_setup || "",
    status: j.status,
    applyStatus: j.apply_status ?? null,
    stage: j.stage || "",
    appliedVia: j.applied_via || "",
    applyConfirmation: j.apply_confirmation || "",
    applyError: j.apply_error || "",
    applyFailureType: j.apply_failure_type || "",
    applyPrepared: (() => { try { const q = JSON.parse(j.apply_prepared || "[]"); return Array.isArray(q) ? q : []; } catch { return []; } })(),
    applyQuestions: (() => { try { const q = JSON.parse(j.apply_questions || "[]"); return Array.isArray(q) ? q : []; } catch { return []; } })(),
    foundDate: j.found_date ?? null,
    coverLetter: j.cover_letter || "",
    statusCheck: j.status_check || "",
    statusCheckedDate: j.status_checked_date || "",
  };
}


/** Where a link opens, in words. LinkedIn and the other boards say so, so the
 *  user knows before tapping that it is not the company's own page. */
export function linkSiteName(url: string): string {
  let host = "";
  try { host = new URL(url).hostname.toLowerCase().replace(/^www\./, ""); } catch { return ""; }
  const known: [string, string][] = [
    ["linkedin.com", "LinkedIn"], ["indeed.com", "Indeed"], ["glassdoor.com", "Glassdoor"],
    ["drushim.co.il", "Drushim"], ["alljobs.co.il", "AllJobs"], ["jobmaster.co.il", "JobMaster"],
    ["builtin.com", "Built In"], ["jobgether.com", "Jobgether"], ["jobright.ai", "Jobright"],
  ];
  for (const [d, name] of known) if (host === d || host.endsWith("." + d)) return name;
  return host;
}

export function openLabel(job: { url: string; linkType: string }): string {
  if (job.linkType === "board" || job.linkType === "aggregator") {
    const site = linkSiteName(job.url);
    return site ? `Open on ${site}` : "Open";
  }
  return "Open";
}

export type TrialItem = {
  id: number; job_id: number; system: string; outcome: string; pressed_by: string; created_at: string;
  verdict_sure: number; verdict_reasons: string[]; mark: "right" | "wrong" | null; mark_note: string | null;
  title: string | null; company: string | null;
};
export type TrialData = {
  items: TrialItem[];
  summary: { filled: number; marked: number; sure_marked: number; sure_wrong: number; unsure_marked: number; wrong: number; systems: string[] };
};
