# Job Hunter extension — Chrome Web Store listing (draft for Gate A)

Item: one item for life (the account has two slots). Visibility: **Unlisted**. Store ID: `fiofcimmhpeglilpfhccepdflphbcdeo` (published 0.8.0, 2026-11-30).
Package: `python3 scripts/build_extension.py` → `dist/job-hunter-extension-<version>.zip`.

## Store listing tab
- **Name:** Job Hunter
- **Summary (≤132 chars):** Fills and sends the job applications you approve in Job Hunter, from your own browser. You review every one first.
- **Description:**
  Job Hunter finds jobs that fit you and prepares each application. This extension finishes the job in your own browser:

  • Open an approved job from the extension: it fills in your details, your CV, your cover letter and the answers Job Hunter prepared.
  • You check the form and press Submit, or let the extension press it for you.
  • The result goes back to your Job Hunter list, so you always know what was sent.

  Works on Comeet, Lever, SmartRecruiters and Greenhouse application forms, in Chrome and in Dia. Press Apply all in Job Hunter and it opens your approved jobs one at a time: you check each form and send it. It never runs on other sites, never reads your browsing history and never solves or gets around a site's human checks.

  You need a Job Hunter account (job-hunter.work).
- **Category:** Productivity (Workflow & Planning)
- **Language:** English
- **Icon:** icons/icon-128.png. **Screenshots (1280×800):** 3 — the popup with jobs, a filled form with the banner, the result in /app (to take on the owner's Mac).

## Privacy practices tab
- **Single purpose:** Fill and send the job applications the user approves in Job Hunter, on the application forms of supported hiring systems.
- **Permission justifications:**
  - `storage`: keeps the connection token, the Job Hunter address and the user's Run A/Run B choice.
  - `activeTab`: reads the current tab's link when the user asks to add that job to Job Hunter from the popup.
  - Host permissions (job-hunter.work, Comeet, Lever, SmartRecruiters, Greenhouse): job-hunter.work to fetch the user's approved jobs, answers, CV and cover letter, to report results, and so the Job Hunter page can start Apply all and connect the extension; the four hiring systems because the extension fills their application forms.
- **Remote code:** No. All code is in the package; the server sends data only.
- **Data usage — collects:** Personally identifiable information (name, email, phone, CV), Website content (the application form's questions), User activity (what was filled and what the site answered). Not: health, financial, authentication, location, web history, personal communications.
- **Certifications:** not sold to third parties; not used or transferred for purposes unrelated to the single purpose; not used for creditworthiness or lending.
- **Privacy policy URL:** https://job-hunter.work/privacy (section 12).

## Test instructions for the reviewer
1. Sign in at https://job-hunter.work with the test account (credentials in the dashboard's test-instructions field; the owner adds the account to `DEVICE_USERS` on Railway).
2. Open https://job-hunter.work/api/device/code and note the 6 digits.
3. Click the extension icon, type the code, press Connect. The approved test jobs appear.
4. Choose **Run A** and press **Open** on a job: the form is filled. **Please do not press Submit** — it would send a real application to a real employer.

## Owner steps at upload (after Gate A)
1. Developer dashboard → **Add new item** → upload the zip.
2. Fill the two tabs above from this file; Visibility → **Unlisted**; Distribution → all regions.
3. Add the test account's email and password in **Test instructions**.
4. **Submit for review.**
