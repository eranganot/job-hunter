// Product analytics in /app (PostHog EU), added 2026-12-01.
//
// Consent first, like the landing page (analytics.py browser_snippet):
// posthog-js runs in cookieless "on_reject" mode, so NOTHING is captured or
// stored until the user answers the banner (AnalyticsConsent.tsx). Accept =
// identified with the same pseudonymous id the server uses ("jh-user-<id>"),
// so browser and server events meet on one person. No thanks = counted with
// PostHog's cookieless hash, never identified. The landing page's answer is
// the same stored answer (same origin, same key), so nobody is asked twice.
//
// What it records: screens viewed ($pageview with `screen`), clicks on links
// and buttons (autocapture with ALL element text masked: a button can show a
// CV line or a name, so only the element type, aria-label and position go),
// heatmaps (click/move positions and scroll depth) and dead clicks, plus the
// named events in track() calls. Never field values, never session replay.
//
// posthog-js is loaded from PostHog's own CDN (the same loader as the landing
// page; the CSP already allows *.posthog.com) and only when /api/me says
// analytics is on - it adds nothing to the app bundle.
type PostHog = any;   // the CDN build, used through a few methods below

/** PostHog's standard snippet stub, written out: queues calls until array.js
 *  arrives, then array.js replays them. No eval, no inline string. */
function installStub() {
  const w = window as any;
  if (w.posthog && w.posthog.__SV) return w.posthog;
  const e: any = w.posthog || [];
  e._i = [];
  e.init = function (key: string, conf: any, name?: string) {
    const g = (t: any, m: string) => {
      const o = m.split(".");
      if (o.length === 2) { t = t[o[0]]; m = o[1]; }
      t[m] = function (...args: unknown[]) { t.push([m, ...args]); };
    };
    const p = document.createElement("script");
    p.type = "text/javascript"; p.crossOrigin = "anonymous"; p.async = true;
    p.src = String(conf.api_host).replace(".i.posthog.com", "-assets.i.posthog.com") + "/static/array.js";
    document.head.appendChild(p);
    let u = e;
    if (name !== undefined) { u = e[name] = []; } else { name = "posthog"; }
    u.people = u.people || [];
    ("capture register register_once unregister opt_out_capturing has_opted_out_capturing opt_in_capturing " +
     "has_opted_in_capturing get_explicit_consent_status reset get_distinct_id identify set_config").split(" ").forEach((m) => g(u, m));
    e._i.push([key, conf, name]);
  };
  e.__SV = 1;
  w.posthog = e;
  return e;
}

export type AnalyticsConfig = { key?: string; host?: string; distinct_id?: string; internal?: boolean };
export type Consent = "granted" | "denied" | "pending" | "off";

let ph: PostHog | null = null;
let started = false;
let cfg: AnalyticsConfig = {};
let consent: Consent = "off";
const listeners = new Set<(c: Consent) => void>();
const early: [string, Record<string, unknown> | undefined][] = [];

function setConsent(c: Consent) {
  consent = c;
  listeners.forEach((fn) => { try { fn(c); } catch { /* ignore */ } });
}

export function onConsentChange(fn: (c: Consent) => void): () => void {
  listeners.add(fn);
  fn(consent);
  return () => { listeners.delete(fn); };
}

export function consentStatus(): Consent { return consent; }

export function initAnalytics(c: AnalyticsConfig | undefined | null) {
  if (started || !c || !c.key) return;
  started = true;
  cfg = c;
  try {
    const posthog = installStub();
    posthog.init(c.key as string, {
      api_host: c.host || "https://eu.i.posthog.com",
      cookieless_mode: "on_reject",
      person_profiles: "identified_only",
      capture_pageview: false,          // screens are sent by screen() below
      capture_pageleave: true,
      autocapture: { dom_event_allowlist: ["click"], element_allowlist: ["a", "button", "label"] },
      mask_all_text: true,
      enable_heatmaps: true,
      capture_dead_clicks: true,
      disable_session_recording: true,
      disable_surveys: true,
      loaded: (p: PostHog) => {
        ph = p;
        p.register({ surface: "app", standalone: isStandalone(), ...(c.internal ? { internal: true } : {}) });
        const st = p.get_explicit_consent_status();
        if (st === "granted") identify();
        if (st === "denied") clicksOff();
        setConsent(st);
        early.splice(0).forEach(([e, props]) => p.capture(e, props));
      },
    });
  } catch { started = false; }
}

function isStandalone(): boolean {
  try { return window.matchMedia("(display-mode: standalone)").matches || !!(navigator as any).standalone; }
  catch { return false; }
}

/** "No thanks": screens are still counted without cookies (cookieless hash),
 *  but clicks, click positions and scroll depth are not - those were asked for. */
function clicksOff() {
  try { ph?.set_config({ autocapture: false, enable_heatmaps: false, capture_dead_clicks: false, capture_pageleave: false }); }
  catch { /* ignore */ }
}

function clicksOn() {
  try { ph?.set_config({ autocapture: { dom_event_allowlist: ["click"], element_allowlist: ["a", "button", "label"] },
                         enable_heatmaps: true, capture_dead_clicks: true, capture_pageleave: true }); }
  catch { /* ignore */ }
}

function identify() {
  if (ph && cfg.distinct_id) ph.identify(cfg.distinct_id);
}

export function answerConsent(yes: boolean) {
  if (!ph) return;
  if (yes) {
    ph.opt_in_capturing(); clicksOn(); identify(); setConsent("granted");
    // The screen on show was dropped while there was no answer: count it now.
    const cur = lastScreen; lastScreen = ""; if (cur) screen(cur);
  }
  else { clicksOff(); ph.opt_out_capturing(); setConsent("denied"); }
}

/** A named product event. Before posthog-js loads it waits; with no answer yet
 *  posthog-js itself drops it (cookieless on_reject). Never pass free text a
 *  user typed, a CV line, a name or an email. */
export function track(event: string, props?: Record<string, unknown>) {
  if (!started) return;
  if (!ph) { if (early.length < 50) early.push([event, props]); return; }
  try { ph.capture(event, props); } catch { /* never break the app */ }
}

let lastScreen = "";
/** One screen of the app: a $pageview whose URL names the screen
 *  (/app/queue, /app/settings/profile...), so web analytics, paths and
 *  funnels can tell the screens apart. */
export function screen(name: string, props?: Record<string, unknown>) {
  if (!name || name === lastScreen) return;
  lastScreen = name;
  const url = window.location.origin + "/app/" + name;
  track("$pageview", { $current_url: url, $pathname: "/app/" + name, screen: name, ...(props || {}) });
}

/** Signing out: the next person on this device is not this one. */
export function resetAnalytics() {
  try { ph?.reset(); } catch { /* ignore */ }
}
