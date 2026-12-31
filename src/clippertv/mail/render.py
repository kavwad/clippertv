"""What an email is made of, and turning it into HTML and plain text.

An email is a list of parts, so both versions always say the same thing. Mail
apps drop web fonts, scripts and style sheets: the HTML is tables with inline
styles, and the headlines are live text in whatever condensed face there is.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

INK, CREAM, WHITE = "#102f37", "#faf6e9", "#ffffff"
RED, TEAL, YELLOW = "#d94626", "#103e43", "#f5a321"


@dataclass(frozen=True)
class Banner:
    """A block of color with the headline in it."""

    big: str
    label: str = ""
    color: str = TEAL
    ink: str = WHITE
    bay: bool = False  # the skyline stands on it
    part: str = "banner"


@dataclass(frozen=True)
class Text:
    text: str
    link: str = ""  # the words in it that are a link
    url: str = ""
    part: str = "text"


@dataclass(frozen=True)
class Note:
    """Smaller text that ends in a link."""

    text: str
    link: str
    url: str
    part: str = "note"


# What, which, and optionally a line under them that explains.
type Row = tuple[str, str] | tuple[str, str, str]


@dataclass(frozen=True)
class Facts:
    rows: tuple[Row, ...]
    part: str = "facts"


@dataclass(frozen=True)
class Bar:
    place: str
    name: str
    rides: int
    share: float  # of the leader's rides, 0 to 1
    color: str
    me: bool


@dataclass(frozen=True)
class Bars:
    """The standings, drawn as on the Race tab: a train each on its track."""

    title: str
    rows: tuple[Bar, ...]
    part: str = "bars"


@dataclass(frozen=True)
class Button:
    label: str
    url: str
    part: str = "button"


@dataclass(frozen=True)
class Divider:
    """Between two halves of an email: the logo's three stripes."""

    part: str = "divider"


Part = Banner | Text | Note | Facts | Bars | Button | Divider


@dataclass(frozen=True)
class Content:
    subject: str
    preview: str  # the line after the subject in an inbox
    parts: tuple[Part, ...]


def plain(name: str) -> str:
    """Someone else's name, safe to put in an email.

    They chose it, so it mustn't be able to carry a link: mail apps turn
    anything like "evil.com" into one.
    """
    text = re.sub(r"[^\w\s'’.,()&-]", " ", name)
    text = re.sub(r"\.(?=\w)|www", " ", text)
    text = " ".join(text.split())
    return text if len(text) <= 40 else text[:39].rstrip() + "…"


_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=True,
    trim_blocks=True,
    lstrip_blocks=True,
)


def to_html(content: Content, *, site: str, manage: str) -> str:
    return _env.get_template("email.html").render(
        c=content,
        site=site,
        manage=manage,
        ink=INK,
        cream=CREAM,
        teal=TEAL,
        stripes=(TEAL, RED, YELLOW),
    )


def _line(what: str, which: str, about: str = "") -> str:
    return f"{what}: {which}. {about}" if about else f"{what}: {which}"


def to_text(content: Content, *, manage: str) -> str:
    out: list[str] = []
    for part in content.parts:
        match part:
            case Banner():
                out.append(f"{part.label}\n{part.big}".strip().upper())
            case Text():
                out.append(part.text)
            case Note():
                out.append(f"{part.text} {part.link}: {part.url}")
            case Facts():
                out.append("\n".join(_line(*row) for row in part.rows))
            case Bars():
                lines = [f"{row.place} {row.name}: {row.rides:,}" for row in part.rows]
                out.append("\n".join([part.title, *lines]))
            case Divider():
                out.append("* * *")
            case Button():
                out.append(f"{part.label}: {part.url}")
    out.append(f"--\nChange emails or unsubscribe: {manage}")
    return "\n\n".join(out) + "\n"
