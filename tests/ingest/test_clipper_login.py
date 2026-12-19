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
        (200, b"", True),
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
