import { useEffect, useState } from "react";
import { BarChart3 } from "lucide-react";
import { answerConsent, onConsentChange, type Consent } from "./lib/analytics";

/* The app's analytics question (2026-12-01), asked once - the landing page's
   answer counts, it is the same stored answer. Shown at the TOP of the screen:
   a bottom banner sat on the swipe card's Pass / Approve buttons once already
   (VerifyEmailBanner, 2026-11-24). Nothing is captured before an answer. */
export function AnalyticsConsent() {
  const [c, setC] = useState<Consent>("off");
  useEffect(() => onConsentChange(setC), []);
  if (c !== "pending") return null;
  return (
    <div className="fixed top-0 left-0 right-0 z-[70] flex justify-center px-3 pt-3 pointer-events-none" role="dialog" aria-label="Analytics cookies">
      <div className="pointer-events-auto max-w-lg w-full bg-gray-800 border border-gray-600 rounded-2xl shadow-2xl p-3.5 flex flex-col sm:flex-row sm:items-center gap-3">
        <div className="flex items-start gap-2.5 flex-1 min-w-0">
          <BarChart3 className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
          <p className="text-sm text-gray-200 leading-snug">
            Can Noa use analytics cookies to learn which screens and buttons people use, so she can improve the app?
            Never what you type or your CV. Nothing is sold or used for ads.{" "}
            <a href="/privacy" className="text-brand-yellow underline">Privacy Policy</a>
          </p>
        </div>
        <div className="flex gap-2 shrink-0">
          <button onClick={() => answerConsent(true)} className="px-3.5 py-2 bg-brand-yellow hover:bg-brand-yellow-hover active:bg-brand-yellow-press text-ink text-sm font-semibold rounded-xl">Accept</button>
          <button onClick={() => answerConsent(false)} className="px-3.5 py-2 bg-gray-700 border border-gray-600 text-gray-200 text-sm font-medium rounded-xl">No thanks</button>
        </div>
      </div>
    </div>
  );
}

/* Settings: change the answer at any time. */
export function AnalyticsChoice() {
  const [c, setC] = useState<Consent>("off");
  useEffect(() => onConsentChange(setC), []);
  if (c === "off") return null;
  const on = c === "granted";
  return (
    <div>
      <label className="flex items-start gap-3 bg-gray-800 border border-gray-700 rounded-xl p-3.5 cursor-pointer">
        <input type="checkbox" checked={on} onChange={() => answerConsent(!on)} className="mt-0.5 w-4 h-4 accent-indigo-500 shrink-0" />
        <span className="text-sm text-gray-200">Analytics cookies
          <span className="block text-xs text-gray-400 mt-0.5">Which screens and buttons you use, to improve the app. Never what you type or your CV.</span></span>
      </label>
    </div>
  );
}
