"""Talking to Resend, without talking to Resend."""

import pytest
import requests

from clippertv.mail import send
from clippertv.mail.render import plain
from clippertv.mail.send import Folder, Message, Refused, Resend, Stopped, TryLater

MESSAGE = Message(
    to="robin@example.com",
    subject="Your December",
    html="<p>hi</p>",
    text="hi",
    unsubscribe="https://clippertv.app/email/t/unsubscribe?kind=month",
    key="month:u1:2026-12",
)


class Reply:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code, self.ok, self._body = status, status < 400, body

    def json(self) -> dict:
        return self._body


def _resend(*replies):
    left, calls = list(replies), []

    def post(url, **sent):
        calls.append(sent)
        reply = left.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return Resend("key", post=post, sleep=lambda _s: None), calls


def test_a_lost_connection_is_retried_as_the_same_email() -> None:
    sender, calls = _resend(requests.Timeout(), Reply(200, {"id": "e1"}))
    assert sender.send(MESSAGE) == "e1"
    keys = {c["headers"]["Idempotency-Key"] for c in calls}
    assert len(calls) == 2 and len(keys) == 1
    assert "u1" not in keys.pop()
    unsubscribe = calls[0]["json"]["headers"]
    assert unsubscribe["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert unsubscribe["List-Unsubscribe"] == f"<{MESSAGE.unsubscribe}>"


@pytest.mark.parametrize(
    ("status", "name", "error", "tries"),
    [
        (422, "validation_error", Refused, 1),
        (401, "missing_api_key", Stopped, 1),
        (403, "invalid_api_key", Stopped, 1),
        (429, "daily_quota_exceeded", Stopped, 1),
        (429, "rate_limit_exceeded", TryLater, send.TRIES),
        (409, "concurrent_idempotent_requests", TryLater, send.TRIES),
        (500, "application_error", TryLater, send.TRIES),
    ],
)
def test_what_an_error_means(status, name, error, tries) -> None:
    sender, calls = _resend(*[Reply(status, {"name": name})] * send.TRIES)
    with pytest.raises(error) as raised:
        sender.send(MESSAGE)
    assert len(calls) == tries
    assert MESSAGE.to not in str(raised.value)


def test_already_sent_with_other_numbers_counts_as_sent() -> None:
    sender, _ = _resend(Reply(409, {"name": "invalid_idempotent_request"}))
    assert sender.send(MESSAGE) == ""


def test_only_production_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEND_API_KEY", "key")
    monkeypatch.delenv("MODAL_IS_REMOTE", raising=False)
    monkeypatch.delenv("CLIPPERTV_PREVIEW", raising=False)
    assert isinstance(send.get_sender(), Folder)
    monkeypatch.setenv("MODAL_IS_REMOTE", "1")
    assert isinstance(send.get_sender(), Resend)
    monkeypatch.setenv("CLIPPERTV_PREVIEW", "1")
    assert isinstance(send.get_sender(), Folder)
    monkeypatch.delenv("CLIPPERTV_PREVIEW")
    monkeypatch.delenv("RESEND_API_KEY")
    with pytest.raises(Stopped):
        send.get_sender()


@pytest.mark.parametrize(
    ("given", "shown"),
    [
        ("Maya", "Maya"),
        ("Zoë O’Brien-Lee", "Zoë O’Brien-Lee"),
        ("evil.com", "evil com"),
        ("http://evil.com/x", "http evil com x"),
        ("a@b.co", "a b co"),
        ("Line\r\nBcc: x", "Line Bcc x"),
        ("x" * 60, "x" * 39 + "…"),
        ("🚎", ""),
    ],
)
def test_names_are_made_safe(given: str, shown: str) -> None:
    assert plain(given) == shown
