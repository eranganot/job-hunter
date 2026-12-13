"""
Opening a CV whose file name is not Latin-1 (2026-12-13, Sentry JOB-HUNTER-1T/-1S).

/api/cv sent the uploaded file's own name in Content-Disposition. Python's
http.server writes headers as Latin-1, so a Hebrew file name ("קורות חיים.pdf")
raised UnicodeEncodeError: user 166 got a 500 on all 5 tries (08:49-08:52).
The name now goes out as RFC 6266/5987: an ASCII fallback in filename= and the
real name, percent-encoded UTF-8, in filename*=.
"""
import http.client
from urllib.parse import quote

import pytest

from tests.test_routes import stack, users, _upload_cv, _PDF  # noqa: F401


def _get_cv(client, query=""):
    c = http.client.HTTPConnection("127.0.0.1", client.port, timeout=10)
    try:
        c.request("GET", "/api/cv" + query, headers=client._headers(None))
        r = c.getresponse()
        return r.status, r.getheader("Content-Disposition") or "", r.read()
    finally:
        c.close()


@pytest.mark.parametrize("name", [
    "קורות חיים.pdf",                 # Hebrew - the production case
    "CV – Dana Levi.pdf",             # en dash: outside Latin-1 too
    "résumé.pdf",                     # Latin-1, but not ASCII
    'Dana "DJ" Levi.pdf',             # a quote would break filename="..."
])
def test_a_cv_named_in_any_language_opens(stack, users, name):
    status, _l, body = _upload_cv(users["a"], filename=name)
    assert status == 200, body
    status, disp, got = _get_cv(users["a"])
    assert status == 200 and got == _PDF, (status, disp)
    assert disp.startswith("inline; ")
    assert ("filename*=UTF-8''" + quote(name, safe="")) in disp
    fallback = disp.split('filename="', 1)[1].split('"', 1)[0]
    assert fallback and fallback.isascii() and '"' not in fallback and fallback.endswith(".pdf")


def test_download_keeps_attachment_and_a_plain_name_is_unchanged(stack, users):
    _upload_cv(users["a"], filename="Dana Levi CV.pdf")
    status, disp, _ = _get_cv(users["a"], "?download=1")
    assert status == 200
    assert disp.startswith('attachment; filename="Dana Levi CV.pdf"')
