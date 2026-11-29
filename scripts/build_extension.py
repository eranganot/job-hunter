#!/usr/bin/env python3
"""Build the Job Hunter extension's Chrome Web Store package (B1.0, 2026-11-29).

    python3 scripts/build_extension.py            # -> dist/job-hunter-extension-<version>.zip

Packs tools/b0-extension exactly as it is and refuses when the package would
not be the one the owner approved at Gate A:
  - the manifest's permissions and hosts must equal APPROVED below,
  - no test or local host (localhost, 127.0.0.1, railway.app),
  - no remote code (eval, new Function, a <script src="http...">),
  - only the files the extension uses (no notes, no .DS_Store).
Widening a permission means changing APPROVED here, in a PR the owner sees.
"""
import json
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "tools", "b0-extension")
DIST = os.path.join(ROOT, "dist")

APPROVED = {
    "permissions": ["storage", "activeTab"],
    "host_permissions": [
        "https://job-hunter.work/*",
        "https://*.comeet.com/*", "https://comeet.com/*", "https://*.comeet.co/*", "https://comeet.co/*",
        "https://jobs.lever.co/*", "https://jobs.eu.lever.co/*",
        "https://jobs.smartrecruiters.com/*",
        # Greenhouse, approved by the owner 2026-11-29 ("yes, add greenhouse").
        "https://boards.greenhouse.io/*", "https://job-boards.greenhouse.io/*", "https://job-boards.eu.greenhouse.io/*",
    ],
}
SHIPPED = (".js", ".html", ".json", ".png")
BAD_HOST = re.compile(r"localhost|127\.0\.0\.1|railway\.app", re.I)
REMOTE_CODE = re.compile(r"\beval\s*\(|new\s+Function\s*\(|<script[^>]+src=[\"']https?:", re.I)


def files():
    out = []
    for dirpath, _dirs, names in os.walk(SRC):
        for n in sorted(names):
            if n.endswith(SHIPPED):
                out.append(os.path.join(dirpath, n))
    return sorted(out)


def check() -> list:
    problems = []
    m = json.load(open(os.path.join(SRC, "manifest.json")))
    for key, want in APPROVED.items():
        if sorted(m.get(key, [])) != sorted(want):
            problems.append("%s differ from the approved list: %s" % (key, sorted(set(m.get(key, [])) ^ set(want))))
    if m.get("manifest_version") != 3:
        problems.append("manifest_version must be 3")
    if not re.fullmatch(r"\d+\.\d+\.\d+", m.get("version", "")):
        problems.append("version must look like 1.2.3")
    for f in files():
        text = open(f, encoding="utf-8", errors="ignore").read() if not f.endswith(".png") else ""
        rel = os.path.relpath(f, SRC)
        if BAD_HOST.search(text):
            problems.append("%s names a test or local host" % rel)
        if REMOTE_CODE.search(text):
            problems.append("%s looks like remote or generated code" % rel)
    return problems


def build() -> str:
    problems = check()
    if problems:
        raise SystemExit("Not packed:\n  " + "\n  ".join(problems))
    version = json.load(open(os.path.join(SRC, "manifest.json")))["version"]
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, "job-hunter-extension-%s.zip" % version)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files():
            z.write(f, os.path.relpath(f, SRC))
    return out


if __name__ == "__main__":
    path = build()
    print("packed %s (%d files)" % (os.path.relpath(path, ROOT), len(zipfile.ZipFile(path).namelist())))
    sys.exit(0)
