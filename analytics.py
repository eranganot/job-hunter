"""analytics.py - product analytics through PostHog (EU), for the launch campaign.

Two halves:

- The browser half (landing page only) is `browser_snippet()`: posthog-js in
  cookieless "on_reject" mode. Nothing is captured and nothing is stored until
  the visitor answers the consent banner. Accept = normal analytics cookies;
  decline = counted with PostHog's cookieless hash, no cookie, no storage
  except the "declined" choice itself.
- The server half is `capture()`: the funnel events (signup, CV, first search,
  first approve = activation, daily app opens for retention) sent from the
  server, keyed by a pseudonymous id ("jh-user-<id>"), never a name or email.
  These are the numbers the campaign is judged on, so they must not depend on
  an ad blocker or a banner.

Off unless JH_POSTHOG_KEY is set (tests, staging, local). capture() never
raises and never blocks a request: events go to a background thread.

Attribution travels in the URL, not a cookie: the landing page appends the
visitor's utm_* / ref parameters and the Noa variant to its sign-up links,
/register carries them as hidden fields (and into Google sign-in's `state`),
and the signup event sets them as person properties, so every later event can
be broken down by channel.
"""
import json
import os
import queue
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

KEY = os.environ.get("JH_POSTHOG_KEY", "").strip()
HOST = (os.environ.get("JH_POSTHOG_HOST", "") or "https://eu.i.posthog.com").strip().rstrip("/")

# entry (2026-12-08): which page the sign-up started on - "register" or "login" - so a
# sign-up with no source can be told apart from one that lost it on the way.
ATTR_KEYS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term", "ref", "noa", "entry")
_SAFE = re.compile(r"[^A-Za-z0-9_.\-]")

# Funnel step (app._funnel) -> PostHog event. "signup" is sent by the signup
# paths themselves, because they carry the attribution.
STEP_EVENTS = {
    "verified": "email_verified",
    "cv": "cv_uploaded",
    "first_search": "first_search_completed",
    "first_approve": "activated",
    "paywall": "paywall_hit",
}


def enabled() -> bool:
    return bool(KEY)


def distinct_id(user_id) -> str:
    return "jh-user-%s" % int(user_id)


def clean_attribution(source) -> dict:
    """utm_* / ref / noa from a query or form dict (values may be lists).
    Only short, plain values survive - nothing else is passed along."""
    out = {}
    for k in ATTR_KEYS:
        v = (source or {}).get(k)
        if isinstance(v, (list, tuple)):
            v = v[0] if v else ""
        v = _SAFE.sub("", str(v or ""))[:64]
        if v:
            out[k] = v
    return out


def encode_attribution(attr: dict) -> str:
    return urllib.parse.urlencode(clean_attribution(attr))


def decode_attribution(text: str) -> dict:
    return clean_attribution(urllib.parse.parse_qs(text or ""))


# ── server-side capture ─────────────────────────────────────────────────────
_q: "queue.Queue" = queue.Queue(maxsize=5000)
_worker = [None]
_sent = {"ok": 0, "failed": 0, "dropped": 0}


def _post(batch):
    body = json.dumps({"api_key": KEY, "batch": batch}).encode()
    req = urllib.request.Request(HOST + "/batch/", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        r.read()


def _run():
    while True:
        batch = [_q.get()]
        try:
            while len(batch) < 50:
                batch.append(_q.get_nowait())
        except queue.Empty:
            pass
        for attempt in (1, 2):
            try:
                _post(batch)
                _sent["ok"] += len(batch)
                break
            except Exception as exc:
                if attempt == 2:
                    _sent["failed"] += len(batch)
                    print("[analytics] %d event(s) not sent: %s" % (len(batch), exc))
                else:
                    time.sleep(2)


def capture(user_id, event: str, props: dict | None = None, set_props: dict | None = None,
            set_once: dict | None = None) -> None:
    """Queue one server-side event for a user. No-op when analytics is off."""
    if not KEY or not user_id:
        return
    try:
        p = dict(props or {})
        p["$lib"] = "job-hunter-server"
        p["$process_person_profile"] = True
        if set_props:
            p["$set"] = set_props
        if set_once:
            p["$set_once"] = set_once
        item = {"event": event, "distinct_id": distinct_id(user_id), "properties": p,
                "timestamp": datetime.now(timezone.utc).isoformat()}
        if _worker[0] is None or not _worker[0].is_alive():
            _worker[0] = threading.Thread(target=_run, name="posthog", daemon=True)
            _worker[0].start()
        _q.put_nowait(item)
    except queue.Full:
        _sent["dropped"] += 1
    except Exception as exc:
        print("[analytics] %s for user %s not queued: %s" % (event, user_id, exc))


# Who is never sent / sent as internal, by user id: "skip" (the resettable test
# account and @job-hunter.test probes), "internal" (an admin), "" (a person).
# app._ANALYTICS_SKIP is this same dict.
_SKIP: dict = {}


def _mode_for(user_id) -> str:
    if user_id not in _SKIP:
        import db as database
        import testaccount
        c = database.get_db()
        try:
            r = c.execute("SELECT email, role FROM users WHERE id=?", (user_id,)).fetchone()
        finally:
            c.close()
        _SKIP[user_id] = ("skip" if (not r or testaccount.is_test_address(r["email"]))
                          else "internal" if str(r["role"] or "") == "admin" else "")
    return _SKIP[user_id]


def track(user_id, event: str, props: dict | None = None, **kw) -> None:
    """capture() for a real person: never the test account or the probes; the
    admin's events carry internal=true. Usable from any module (device.py,
    gemini.py), not just app.py. Never raises."""
    if not KEY or not user_id:
        return
    try:
        mode = _mode_for(user_id)
        if mode == "skip":
            return
        p = dict(props or {})
        if mode == "internal":
            p["internal"] = True
        capture(user_id, event, p, **kw)
    except Exception as exc:
        print("[analytics] %s for user %s not sent: %s" % (event, user_id, exc))


def ai_generation(user_id, purpose: str, model: str, input_tokens: int, output_tokens: int,
                  latency_s: float, ok: bool = True, error: str = "", total_tokens: int = 0) -> None:
    """One Gemini call as PostHog LLM analytics ($ai_generation). Metadata only:
    model, tokens, cost, latency, which feature asked. Never the prompt, the
    answer, a CV or a job - $ai_input / $ai_output are deliberately absent.
    Calls with no user (the scheduler's shared work) go under "jh-system"."""
    if not KEY:
        return
    try:
        import costreport
        total = int(total_tokens or 0) or int(input_tokens or 0) + int(output_tokens or 0)
        usd = costreport.gemini_usd(int(input_tokens or 0), total, model) if ok else 0.0
        props = {"$ai_provider": "google", "$ai_model": model, "$ai_input_tokens": int(input_tokens or 0),
                 "$ai_output_tokens": int(output_tokens or 0), "$ai_latency": round(float(latency_s or 0), 3),
                 "$ai_total_cost_usd": round(float(usd or 0), 6), "$ai_is_error": not ok,
                 "$ai_span_name": purpose, "feature": purpose}
        if not ok:
            props["$ai_error"] = (error or "")[:200]
        if user_id:
            track(user_id, "$ai_generation", props)
        else:
            p = dict(props, **{"$lib": "job-hunter-server", "$process_person_profile": False})
            _enqueue({"event": "$ai_generation", "distinct_id": "jh-system", "properties": p,
                      "timestamp": datetime.now(timezone.utc).isoformat()})
    except Exception as exc:
        print("[analytics] $ai_generation not sent: %s" % exc)


def _enqueue(item) -> None:
    try:
        if _worker[0] is None or not _worker[0].is_alive():
            _worker[0] = threading.Thread(target=_run, name="posthog", daemon=True)
            _worker[0].start()
        _q.put_nowait(item)
    except queue.Full:
        _sent["dropped"] += 1


def browser_config() -> dict:
    """What /app needs to start posthog-js (the project key is public by design)."""
    return {"key": KEY, "host": HOST} if KEY else {}


# Our own scripts (job-hunter-smoke/1.0, job-hunter-loadtest/1) were counted as
# visitors: none of these words matched them (found 2026-12-01).
_BOT = re.compile(r"bot|crawl|spider|slurp|preview|facebookexternalhit|embedly|monitor|curl|python|headless"
                  r"|job-hunter-", re.I)


def capture_anonymous(event: str, props: dict | None = None, user_agent: str = "", ip: str = "") -> None:
    """An event with no person behind it (a landing-page view): a random id,
    no profile, no cookie. Bots and link previews are skipped.

    The user agent goes along as `$raw_user_agent` and the caller's address as
    `$ip` (2026-12-01, PostHog inbox report "landing-page view count mixes
    campaign and other traffic"): without them PostHog could not tell people
    from crawlers ($virt_is_bot / $virt_traffic_type read the user agent), and
    every view was placed in the server's own city. The project has
    "anonymize IPs" on, so PostHog uses the address for the country and the bot
    check and does not store it."""
    if not KEY or _BOT.search(user_agent or ""):
        return
    try:
        import uuid
        p = dict(props or {})
        p["$lib"] = "job-hunter-server"
        p["$process_person_profile"] = False
        if user_agent:
            p["$raw_user_agent"] = str(user_agent)[:400]
        if ip and ip != "?":
            p["$ip"] = str(ip)[:64]
        _enqueue({"event": event, "distinct_id": "anon-" + uuid.uuid4().hex, "properties": p,
                  "timestamp": datetime.now(timezone.utc).isoformat()})
    except Exception as exc:
        print("[analytics] %s not queued: %s" % (event, exc))


def landing_nav(referrer_host: str, request_host: str, public_url: str = "") -> str:
    """"internal" when the visitor came from one of our own pages (job-hunter.work
    or www.job-hunter.work: a Back link from /register, /privacy, the logo), else
    "arrival". A return to the home page is not a new arrival, so a campaign's
    sign-ups per view are counted over arrivals only."""
    ref = (referrer_host or "").lower().split(":")[0]
    if not ref:
        return "arrival"
    own = {h.lower().split(":")[0] for h in (request_host or "",
                                            urllib.parse.urlparse(public_url or "").netloc) if h}
    strip = lambda h: h[4:] if h.startswith("www.") else h
    return "internal" if strip(ref) in {strip(h) for h in own} else "arrival"


def health() -> dict:
    return {"enabled": enabled(), "host": HOST if enabled() else "", **_sent, "queued": _q.qsize()}


_opened: dict = {}


def app_opened(user_id) -> None:
    """At most one `app_opened` per user per (Israel) day: the retention signal."""
    if not KEY or not user_id:
        return
    try:
        from zoneinfo import ZoneInfo
        day = datetime.now(ZoneInfo("Asia/Jerusalem")).strftime("%Y-%m-%d")
    except (ImportError, KeyError, ValueError):   # no tz database: UTC days are close enough
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if _opened.get(user_id) == day:
        return
    _opened[user_id] = day
    capture(user_id, "app_opened")


# ── browser snippet (landing page) ──────────────────────────────────────────
_BANNER_CSS = """
.cc{position:fixed;left:1rem;right:1rem;bottom:1rem;z-index:50;max-width:34rem;margin:0 auto;background:#12291f;
    border:1px solid #2c4a3c;border-radius:1rem;padding:1rem 1.1rem;color:#c4d4c6;font-size:.95rem;line-height:1.45;
    box-shadow:0 10px 30px rgba(0,0,0,.35);display:none}
.cc.on{display:block}
.cc p{margin:0 0 .8rem}.cc a{color:#ffd766}
.cc .row{display:flex;gap:.6rem;flex-wrap:wrap}
.cc button{font:inherit;font-weight:650;border-radius:.7rem;padding:.55rem 1rem;cursor:pointer;border:1.5px solid #2c4a3c;
    background:transparent;color:#fbf6e6}
.cc button.yes{background:#ffd766;border-color:#ffd766;color:#1f1a05}
"""


BANNER_ASK = ("Can Noa use analytics cookies to learn how people use this page? Either way, nothing is sold or used "
              "for ads.")
BANNER_ASK_META = ("Can Noa use cookies to learn how people use this page, and to measure our own ads on Facebook "
                   "and Instagram (Meta)? Either way, nothing is sold.")


def browser_snippet(page: str, extra: dict | None = None) -> str:
    """posthog-js + consent banner + attribution on sign-up links, for a public
    page. Always includes the link-attribution part (it only rewrites URLs);
    the PostHog part only when analytics is on."""
    props = json.dumps(dict(page=page, **(extra or {})))
    link_js = """
(function(){
  var q=new URLSearchParams(location.search),keep=new URLSearchParams();
  ["utm_source","utm_medium","utm_campaign","utm_content","utm_term","ref"].forEach(function(k){var v=q.get(k);if(v)keep.set(k,v)});
  var noa=document.body.getAttribute("data-noa");if(noa)keep.set("noa",noa);
  var s=keep.toString();
  // Sign in carries it too (2026-12-08): "Continue with Google" on /login creates an
  // account for a new address, and 30 of the first 103 sign-ups arrived with no source.
  if(s){document.querySelectorAll('a[href="/register"],a[href="/login"]').forEach(function(a){a.setAttribute("href",a.getAttribute("href")+"?"+s)})}
})();"""
    if not KEY:
        return "<script>%s</script>" % link_js
    ph = """
!function(t,e){var o,n,p,r;e.__SV||(window.posthog=e,e._i=[],e.init=function(i,s,a){function g(t,e){var o=e.split(".");2==o.length&&(t=t[o[0]],e=o[1]),t[e]=function(){t.push([e].concat(Array.prototype.slice.call(arguments,0)))}}(p=t.createElement("script")).type="text/javascript",p.crossOrigin="anonymous",p.async=!0,p.src=s.api_host.replace(".i.posthog.com","-assets.i.posthog.com")+"/static/array.js",(r=t.getElementsByTagName("script")[0]).parentNode.insertBefore(p,r);var u=e;for(void 0!==a?u=e[a]=[]:a="posthog",u.people=u.people||[],u.toString=function(t){var e="posthog";return"posthog"!==a&&(e+="."+a),t||(e+=" (stub)"),e},u.people.toString=function(){return u.toString(1)+".people (stub)"},o="init capture register register_once unregister opt_out_capturing has_opted_out_capturing opt_in_capturing has_opted_in_capturing get_explicit_consent_status reset get_distinct_id".split(" "),n=0;n<o.length;n++)g(u,o[n]);e._i.push([i,s,a])},e.__SV=1)}(document,window.posthog||[]);
posthog.init(%(key)s,{api_host:%(host)s,cookieless_mode:"on_reject",person_profiles:"identified_only",
  disable_session_recording:true,disable_surveys:true,capture_pageview:false,
  // Clicks on links and buttons ($autocapture, with their text; never what is typed
  // in a field) and the deepest scroll on leaving ($pageleave carries
  // $prev_pageview_max_scroll_percentage). The owner, 26 Nov: "button clicked, scroll".
  autocapture:{dom_event_allowlist:["click"],element_allowlist:["a","button","summary"]},
  capture_pageleave:true,
  // Heatmaps (the owner, 1 Dec: "how users use/read/click"): where people click,
  // move and how far they scroll, shown over the page in PostHog's toolbar.
  // Positions only - never text typed into a field. Same consent as the rest.
  enable_heatmaps:true,capture_dead_clicks:true,
  loaded:function(ph){ph.register(%(props)s);
    if(ph.get_explicit_consent_status()==="denied")jhClicksOff(ph);ph.capture("$pageview");
    jhAsk()}});
// The banner must not depend on PostHog loading: ad and tracker blockers stop its
// script, and then nothing asked about Meta either (found 2026-11-17). Decided here
// from PostHog's own stored answer (localStorage __ph_opt_in_out_<key>) and ours.
function jhAsk(){try{var c=document.getElementById("cc");if(!c)return;
  var ph=(window.posthog&&posthog.__loaded)?posthog.get_explicit_consent_status()==="pending"
         :localStorage.getItem("__ph_opt_in_out_"+%(key)s)===null;
  if(ph||(window.jhMetaAsk&&jhMetaAsk()))c.classList.add("on")}catch(e){}}
setTimeout(jhAsk,2500);
// "No thanks": visits are still counted without cookies, but not clicks, click
// positions (heatmaps) or scroll depth - those were what the banner asked for.
function jhOk(){try{return posthog.__loaded&&posthog.get_explicit_consent_status()==="granted"}catch(e){return false}}
function jhClicksOff(ph){try{ph.set_config({autocapture:false,enable_heatmaps:false,capture_dead_clicks:false,capture_pageleave:false})}catch(e){}}
function jhConsent(yes){if(yes){posthog.opt_in_capturing();try{posthog.set_config({autocapture:{dom_event_allowlist:["click"],element_allowlist:["a","button","summary"]},enable_heatmaps:true,capture_dead_clicks:true,capture_pageleave:true})}catch(e){}}
  else{if(posthog.__loaded)jhClicksOff(posthog);posthog.opt_out_capturing()}
  if(window.jhMeta){jhMeta(yes)}document.getElementById("cc").classList.remove("on")}
function jhCookieSettings(){document.getElementById("cc").classList.add("on");return false}
// Which sections were seen (once each, half on screen) and which FAQ answers were opened.
(function(){try{var secs=document.querySelectorAll("main section");if(!secs.length||!window.IntersectionObserver)return;
  var seen={};var io=new IntersectionObserver(function(es){es.forEach(function(en){if(!en.isIntersecting)return;
    var el=en.target,i=Array.prototype.indexOf.call(secs,el);if(seen[i])return;seen[i]=1;
    var h=el.querySelector("h1,h2");if(jhOk())posthog.capture("section_viewed",{section:el.id||(h?h.textContent.trim().slice(0,60):"section "+i),index:i});
    io.unobserve(el)})},{threshold:0.5});
  secs.forEach(function(el){io.observe(el)})}catch(e){}})();
document.addEventListener("toggle",function(e){var d=e.target;if(d&&d.tagName==="DETAILS"&&d.open){var s=d.querySelector("summary");
  if(jhOk())posthog.capture("faq_opened",{question:s?s.textContent.trim().slice(0,80):""})}},true);
document.addEventListener("click",function(e){var a=e.target.closest&&e.target.closest('a[href^="/register"]');
  if(a&&jhOk()){posthog.capture("cta_clicked",{label:a.textContent.trim(),place:a.getAttribute("data-place")||""})}});
""" % {"key": json.dumps(KEY), "host": json.dumps(HOST), "props": props}
    import metapixel
    # One Accept covers what the banner names, so the wording changes with what runs:
    # Meta's pixel (metapixel.py) loads only after Accept on the banner that names Meta.
    ask = BANNER_ASK_META if metapixel.browser_enabled() else BANNER_ASK
    banner = ('<div class="cc" id="cc" role="dialog" aria-label="Cookies">'
              '<p>%s <a href="/privacy">Privacy Policy</a></p><div class="row">'
              '<button class="yes" type="button" onclick="jhConsent(true)">Accept</button>'
              '<button type="button" onclick="jhConsent(false)">No thanks</button></div></div>' % ask)
    return "<style>%s</style>%s<script>%s%s%s</script>" % (_BANNER_CSS, banner, link_js, ph, metapixel.consent_js())
