"""Handing an email to Resend, or to a folder anywhere but production."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import requests

from clippertv import logs

API = "https://api.resend.com/emails"
SENDER = "ClipperTV <tap@clippertv.app>"  # replies reach a person
SPACING_SECONDS = 0.6  # Resend takes a few requests a second
TRIES = 3


class SendError(Exception):
    """Not sent. Says why without the address."""


class Refused(SendError):
    """This email will never go, however often it's tried."""


class TryLater(SendError):
    """This one may go another time."""


class Stopped(SendError):
    """Nothing will go for now: the key, the domain or the day's limit."""


@dataclass(frozen=True)
class Message:
    to: str
    subject: str
    html: str
    text: str
    unsubscribe: str  # takes a POST with no questions asked
    key: str  # the same for every try at the same email


class Sender(Protocol):
    def send(self, message: Message) -> str:
        """Send it and return the provider's id for it, or raise SendError."""
        ...


class Resend:
    def __init__(
        self,
        api_key: str,
        post: Callable[..., Any] = requests.post,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key, self._post, self._sleep = api_key, post, sleep

    def send(self, message: Message) -> str:
        error: TryLater | None = None
        for attempt in range(TRIES):
            self._sleep(SPACING_SECONDS * 4**attempt)
            try:
                return self._send(message)
            except TryLater as e:
                error = e
        assert error
        raise error

    def _send(self, message: Message) -> str:
        body = {
            "from": SENDER,
            "to": [message.to],
            "subject": message.subject,
            "html": message.html,
            "text": message.text,
            "headers": {
                # Gmail's and Apple Mail's own unsubscribe button.
                "List-Unsubscribe": f"<{message.unsubscribe}>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
            },
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Idempotency-Key": hashlib.sha256(message.key.encode()).hexdigest(),
        }
        try:
            reply = self._post(API, json=body, headers=headers, timeout=20)
        except requests.RequestException as e:
            raise TryLater(type(e).__name__) from None
        if reply.ok:
            with contextlib.suppress(ValueError):
                return str(reply.json().get("id", ""))
            return ""
        try:
            name = str(reply.json().get("name", ""))
        except ValueError:
            name = ""
        status = reply.status_code
        if name == "invalid_idempotent_request":
            return ""  # An earlier try did go; its numbers have moved since.
        said = f"Resend answered {status} {name}".strip()
        if status in (401, 403) or "quota" in name:
            raise Stopped(said)
        if status in (409, 429) or status >= 500:
            raise TryLater(said)
        raise Refused(said)


class Folder:
    """Writes emails to files, to look at."""

    def __init__(self, path: Path = Path("tmp/emails")) -> None:
        self.path = path

    def send(self, message: Message) -> str:
        self.path.mkdir(parents=True, exist_ok=True)
        name = re.sub(r"[^\w-]+", "-", message.key)[:80]
        (self.path / f"{name}.html").write_text(message.html)
        (self.path / f"{name}.txt").write_text(
            f"Subject: {message.subject}\n\n{message.text}"
        )
        (self.path / f"{name}.json").write_text(
            json.dumps({"to": message.to, "unsubscribe": message.unsubscribe})
        )
        return name


def get_sender() -> Sender:
    """Resend in production; nobody gets mail from anywhere else."""
    if not logs.in_production():
        return Folder()
    key = os.getenv("RESEND_API_KEY")
    if not key:
        raise Stopped("RESEND_API_KEY isn't set")
    return Resend(key)
