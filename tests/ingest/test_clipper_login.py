"""Clipper login: which failures mean "Clipper refused us" vs bad credentials."""

import pytest
import requests
from requests.adapters import BaseAdapter

from clippertv.ingest.clipper import (
    ClipperAuthError,
    ClipperSession,
    ClipperUnavailable,
    download_csv,
    login,
)

_LOGIN_FORM = b'<form><input name="_csrf" value="tok"></form>'


class _StatusAdapter(BaseAdapter):
    """Transport stub: answers every request with one status code.

    With ``post``, GETs get a working login form and POSTs get ``post``'s status.
    """

    def __init__(
        self,
        status: int,
        body: bytes = b"<html>blocked</html>",
        post: int | None = None,
    ) -> None:
        super().__init__()
        self.status = status
        self.body = body
        self.post = post

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: object = None,
        verify: object = True,
        cert: object = None,
        proxies: object = None,
    ) -> requests.Response:
        resp = requests.Response()
        resp.status_code = self.status
        resp._content = self.body
        if self.post is not None:
            is_post = request.method == "POST"
            resp.status_code = self.post if is_post else 200
            resp._content = b"" if is_post else _LOGIN_FORM
        resp.url = request.url
        resp.request = request
        return resp

    def close(self) -> None:
        pass


@pytest.mark.parametrize("status", [403, 429, 503])
def test_login_page_refused_is_clipper_unavailable(status: int) -> None:
    """A non-200 on the login page (before credentials are sent) is Clipper's
    doing, so it must not look like a credentials failure."""
    session = ClipperSession()
    session.mount("https://", _StatusAdapter(status))

    with pytest.raises(ClipperUnavailable, match=str(status)):
        login(session, "user@example.com", "password")


def test_login_page_without_form_is_clipper_unavailable() -> None:
    """A 200 block/challenge page with no login form: still Clipper's doing."""
    session = ClipperSession()
    session.mount("https://", _StatusAdapter(200, b"<html>checking browser</html>"))

    with pytest.raises(ClipperUnavailable, match="no login form"):
        login(session, "user@example.com", "password")


@pytest.mark.parametrize(
    ("status", "body", "site_side"),
    [
        (503, b"unavailable", True),  # server error, after retries
        (404, b"<a href=/50x.html>", True),  # Clipper's 50x page as a 404
        # The login was accepted moments before, and a wrong password fails at
        # login, so these are Clipper's faults (a dropped session retries
        # tomorrow anyway).
        (404, b"not found", True),
        (401, b"denied", False),  # may be the session or credentials: re-login
        (403, b"denied", False),
    ],
)
def test_download_csv_failure_classification(
    monkeypatch: pytest.MonkeyPatch, status: int, body: bytes, site_side: bool
) -> None:
    """Only clearly site-side download failures skip the re-login flag."""
    monkeypatch.setattr("clippertv.ingest.clipper.time.sleep", lambda s: None)
    session = ClipperSession()
    session.mount("https://", _StatusAdapter(status, body))
    session.csrf_token = "token"

    with pytest.raises(RuntimeError) as info:
        download_csv(session, "2026-11-01", "2026-11-28")
    assert isinstance(info.value, ClipperUnavailable) is site_side
    assert isinstance(info.value, ClipperAuthError) is not site_side


@pytest.mark.parametrize(
    ("status", "site_side"), [(429, True), (502, True), (403, False), (401, False)]
)
def test_login_post_failure_classification(status: int, site_side: bool) -> None:
    """After credentials are posted, only rate limits and 5xx are Clipper's."""
    session = ClipperSession()
    session.mount("https://", _StatusAdapter(200, post=status))

    with pytest.raises(RuntimeError) as info:
        login(session, "user@example.com", "password")
    assert isinstance(info.value, ClipperUnavailable) is site_side
    assert isinstance(info.value, ClipperAuthError) is not site_side


class _LoginAdapter(BaseAdapter):
    """GET: the login form. POST: ``post_body`` with a 200, as Clipper does."""

    def __init__(self, post_body: bytes) -> None:
        super().__init__()
        self.post_body = post_body

    def send(
        self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None
    ):
        resp = requests.Response()
        resp.status_code = 200
        resp._content = self.post_body if request.method == "POST" else _LOGIN_FORM
        resp.url = request.url
        resp.request = request
        return resp

    def close(self) -> None:
        pass


# Trimmed from Clipper's real answer to a wrong password (Dec 2026): 200, no
# redirect, the login form again with an error.
_WRONG_PASSWORD_PAGE = (
    b"<title>Log In</title><p>Oops! There are errors in your submission."
    b" This email address and password combination does not match our records."
    b" Please try again.</p><form><input name='_csrf' value='t'>"
    b"<input type='email' name='username'><input type='password' name='password'>"
    b"</form>"
)
_DASHBOARD = b"<title>Dashboard</title><input name='_csrf' value='t'><a>Logout</a>"


def test_wrong_password_fails_at_login() -> None:
    session = ClipperSession()
    session.mount("https://", _LoginAdapter(_WRONG_PASSWORD_PAGE))

    with pytest.raises(ClipperAuthError, match="didn't accept"):
        login(session, "user@example.com", "wrong")


def test_login_form_without_the_error_text_is_still_a_failure() -> None:
    page = b"<title> Log In </title><form><input name='_csrf' value='t'></form>"
    session = ClipperSession()
    session.mount("https://", _LoginAdapter(page))

    with pytest.raises(ClipperAuthError):
        login(session, "user@example.com", "wrong")


def test_dashboard_means_signed_in() -> None:
    session = ClipperSession()
    session.mount("https://", _LoginAdapter(_DASHBOARD))

    login(session, "user@example.com", "right")
    assert session.csrf_token == "t"


def test_session_retries_blips() -> None:
    """Connection errors, 429 and 5xx get retried by the session itself."""
    retry = ClipperSession().get_adapter("https://www.clippercard.com").max_retries
    assert retry.total == 3
    assert {429, 503} <= set(retry.status_forcelist or ())
    assert retry.allowed_methods is None  # POSTs too


def test_long_ranges_come_back_one_csv_per_chunk(monkeypatch) -> None:
    from clippertv.ingest import clipper

    asked = []

    def fake_download(session, start, end, **_):
        asked.append((start, end))
        return "ACCOUNT NUMBER,TRIP ID\n1,t\n" if len(asked) == 1 else ""

    monkeypatch.setattr(clipper, "download_csv", fake_download)
    texts = clipper.download_transactions(ClipperSession(), "2026-10-01", "2026-12-15")

    assert asked == [
        ("2026-10-01", "2026-10-31"),
        ("2026-11-01", "2026-12-01"),
        ("2026-12-02", "2026-12-15"),
    ]
    assert texts == ["ACCOUNT NUMBER,TRIP ID\n1,t\n"]  # empty chunks dropped


def test_chunks_are_spaced_out(monkeypatch) -> None:
    from clippertv.ingest import clipper

    waits: list[float] = []
    monkeypatch.setattr(clipper, "download_csv", lambda s, a, b, **_: "H\n")
    monkeypatch.setattr(clipper.time, "sleep", waits.append)
    clipper.download_transactions(
        ClipperSession(), "2026-10-01", "2026-12-15", pause=2.0
    )

    # A wait between chunks, none before the first.
    assert len(waits) == 2
    assert all(1.0 <= w <= 3.0 for w in waits)


def test_newest_first_reverses_the_chunks(monkeypatch) -> None:
    from clippertv.ingest import clipper

    asked = []
    monkeypatch.setattr(
        clipper, "download_csv", lambda s, a, b, **_: asked.append(a) or "H\n"
    )
    chunks = clipper.iter_transactions(
        ClipperSession(), "2026-10-01", "2026-12-15", newest_first=True
    )
    assert list(chunks) == ["H\n"] * 3
    assert asked == ["2026-12-02", "2026-11-01", "2026-10-01"]


def test_empty_download_means_no_rides() -> None:
    """Clipper sends an empty 200 for a window with no rides (before the
    account existed, or a month off transit); that's not an outage."""
    session = ClipperSession()
    session.mount("https://", _StatusAdapter(200, b""))
    session.csrf_token = "token"

    assert download_csv(session, "2025-10-20", "2025-11-19") == ""


def test_a_web_page_instead_of_a_csv_is_clipper_unavailable(monkeypatch):
    """A page sent with a 200 isn't a history with no rides in it."""
    session = ClipperSession()
    session.csrf_token = "token"
    session.mount("https://", _StatusAdapter(200, b"\n<!DOCTYPE html><html></html>"))
    with pytest.raises(ClipperUnavailable, match="web page"):
        download_csv(session, "2026-11-01", "2026-11-28")
