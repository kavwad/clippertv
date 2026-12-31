"""Wide events: one structured line per unit of work (clippertv.logs)."""

import ast
import json
import logging
from pathlib import Path

import pytest
import requests
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, EmailStr, ValidationError

from clippertv import logs
from clippertv.web.request_log import RequestLogMiddleware


@pytest.fixture
def events(caplog):
    """The fields of every event emitted during the test."""
    caplog.set_level(logging.INFO, logger="clippertv")

    def read() -> list[dict]:
        return [r.fields for r in caplog.records if hasattr(r, "fields")]

    return read


def test_one_event_per_block_with_duration_and_outcome(events):
    with logs.event("rebuild", trigger="test") as ev:
        ev["boardings"] = 3
    [line] = events()
    assert line["event"] == "rebuild"
    assert line["trigger"] == "test"
    assert line["boardings"] == 3
    assert line["outcome"] == "ok"
    assert line["duration_ms"] >= 0


def test_an_exception_marks_the_event_and_carries_on(events, caplog):
    with pytest.raises(ValueError), logs.event("rebuild"):
        raise ValueError("bad row")
    [line] = events()
    assert line["outcome"] == "error"
    assert line["error"]["type"] == "ValueError"
    assert line["error"]["message"] == "bad row"
    assert "Traceback" in line["error"]["stack"]
    assert caplog.records[-1].levelno == logging.ERROR


def test_annotate_and_incr_reach_the_innermost_open_event(events):
    logs.annotate(lost=True)  # no event open: nothing happens
    with logs.event("outer"):
        logs.annotate(user_id="u1")
        with logs.event("inner"):
            logs.incr("db.statements")
            logs.incr("db.statements")
            logs.incr("db.ms", 1.25)
        logs.incr("db.statements")
    inner, outer = events()
    assert inner["db"] == {"statements": 2, "ms": 1.2}
    assert outer["db"] == {"statements": 1}
    assert outer["user_id"] == "u1"
    assert "user_id" not in inner


def test_fail_marks_an_error_without_raising(events):
    with logs.event("ingest.user"):
        logs.fail("Clipper refused the login", kind="auth")
    [line] = events()
    assert line["outcome"] == "error"
    assert line["error"] == {"message": "Clipper refused the login", "kind": "auth"}


def test_trouble_the_code_got_past_is_a_warning(events, caplog):
    with logs.event("ingest.user"):
        logs.trouble("orders_error", KeyError("DATE"))
    [line] = events()
    assert line["orders_error"] == "KeyError: 'DATE'"
    assert line["outcome"] == "ok"
    assert caplog.records[-1].levelno == logging.WARNING


def _raised_by_requests(url: str) -> requests.RequestException:
    resp = requests.Response()
    resp.status_code, resp.url = 404, url
    try:
        resp.raise_for_status()
    except requests.RequestException as exc:
        return exc
    raise AssertionError


def _refused_by_pydantic() -> ValidationError:
    class Rider(BaseModel):
        email: EmailStr

    with pytest.raises(ValidationError) as info:
        Rider(email="maria.lopez")  # not an address
    return info.value


@pytest.mark.parametrize(
    ("exc", "said"),
    [
        (_raised_by_requests("https://hc.example/s3cret"), "HTTPError: HTTP 404"),
        (requests.ConnectionError("url: /s3cret"), "ConnectionError: no answer"),
        (_refused_by_pydantic(), "ValidationError: email: value_error"),
        (
            ValueError("could not convert string to float: 'Maria'"),
            "ValueError: could not convert string to float: '...'",
        ),
        (
            ValueError('Hrana: `error: {"message": "no such table: rides"}`'),
            'ValueError: Hrana: `error: {"message": "no such table: rides"}`',
        ),
        (
            RuntimeError("no card 100000000002 for maria@example.com"),
            "RuntimeError: no card <number> for <email>",
        ),
        (
            RuntimeError("GET https://u:pw@db.example/v2?token=s3cret failed"),
            "RuntimeError: GET https://db.example/... failed",
        ),
        (
            RuntimeError("retry /download?token=s3cret with Bearer abc.def"),
            "RuntimeError: retry /... with Bearer <token>",
        ),
        (KeyError("csrf"), "KeyError: 'csrf'"),
    ],
)
def test_an_exception_is_described_without_what_it_quotes(exc, said):
    assert logs.describe(exc) == said


def test_no_private_text_in_the_stack_of_any_exception_in_the_chain(events):
    name, message = "Maria", "no row for maria@example.com"
    with pytest.raises(RuntimeError), logs.event("rebuild"):
        try:
            int(name)
        except ValueError as e:
            raise RuntimeError(message) from e
    [line] = events()
    assert "no row for <email>" in line["error"]["stack"]
    assert "invalid literal for int()" in line["error"]["stack"]
    assert "maria" not in json.dumps(line).lower()


def _calls() -> list[tuple[str, ast.Call]]:
    """Each call to a ``logs`` function in the app, with where it is."""
    root = Path(logs.__file__).parents[2]
    found = []
    for path in [*root.glob("src/clippertv/**/*.py"), *root.glob("modal_*.py")]:
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "logs"
            ):
                found.append((f"{path.name}:{node.lineno}", node))
    return found


def test_every_event_is_on_the_list_and_logged_somewhere():
    names = set()
    for where, call in _calls():
        if call.func.attr in ("event", "error"):
            assert isinstance(call.args[0], ast.Constant), f"{where}: a fixed name"
            names.add(call.args[0].value)
    assert names == set(logs.EVENTS)


def test_no_exception_is_logged_as_text():
    """``logs.describe(e)`` or ``logs.trouble()``, never ``str(e)`` or ``{e}``."""
    for where, call in _calls():
        for node in ast.walk(call):
            raw = isinstance(node, ast.FormattedValue) or (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("str", "repr")
            )
            if raw:
                value = node.value if isinstance(node, ast.FormattedValue) else None
                value = value or (node.args[0] if node.args else None)
                named = isinstance(value, ast.Name) and value.id
                assert named not in ("e", "exc", "err"), where


def test_json_lines_carry_the_environment(monkeypatch):
    monkeypatch.setenv("GIT_COMMIT", "abc123def4567890")
    monkeypatch.setenv("MODAL_REGION", "us-west")
    monkeypatch.setenv("MODAL_IS_REMOTE", "1")
    monkeypatch.setenv("LOG_FORMAT", "json")
    logs.configure("web")
    try:
        record = logging.LogRecord("clippertv", logging.INFO, "", 0, "", (), None)
        record.fields = {"event": "request", "status": 200}
        handler = logging.getLogger().handlers[0]
        line = json.loads(handler.format(record))
    finally:
        monkeypatch.delenv("GIT_COMMIT")
        monkeypatch.delenv("MODAL_REGION")
        monkeypatch.delenv("MODAL_IS_REMOTE")
        logs.configure("test")
    assert line["service"] == "web"
    assert line["environment"] == "production"
    assert line["commit"] == "abc123def456"
    assert line["region"] == "us-west"
    assert line["event"] == "request"
    assert line["level"] == "info"


def test_text_format_is_key_value():
    record = logging.LogRecord("clippertv", logging.ERROR, "", 0, "", (), None)
    record.fields = {"event": "ingest.user", "rows": {"new": 2}, "note": "a b"}
    text = logs._TextFormatter().format(record)
    assert text == 'ERROR ingest.user rows.new=2 note="a b"'


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestLogMiddleware)

    @app.get("/rides/{ride_id}")
    def ride(ride_id: str):
        logs.annotate(user_id="u1")
        return {"id": ride_id}

    @app.get("/missing")
    def missing():
        raise HTTPException(404)

    @app.get("/boom")
    def boom():
        raise RuntimeError("kaboom")

    return app


def test_one_request_event_per_request(events):
    client = TestClient(_app())
    client.get("/rides/42?period=2026-12&stop=Embarcadero", headers={"cf-ray": "r1"})
    [line] = [e for e in events() if e["event"] == "request"]
    assert line["request_id"] == "r1"
    assert line["method"] == "GET"
    assert line["path"] == "/rides/42"
    assert line["route"] == "/rides/{ride_id}"
    assert line["status"] == 200
    assert line["outcome"] == "ok"
    assert line["user_id"] == "u1"
    # Parameter names only: a ride filter's values name places a rider goes.
    assert line["query_keys"] == ["period", "stop"]
    assert "Embarcadero" not in json.dumps(line)


def test_a_4xx_is_not_an_error_but_a_crash_is(events):
    client = TestClient(_app(), raise_server_exceptions=False)
    client.get("/missing")
    client.get("/boom")
    missing, boom = [e for e in events() if e["event"] == "request"]
    assert (missing["status"], missing["outcome"]) == (404, "ok")
    assert (boom["status"], boom["outcome"]) == (500, "error")
    assert boom["error"]["type"] == "RuntimeError"


@pytest.fixture
def pages(monkeypatch):
    """Turn paging on as in production and record what would be sent."""
    from clippertv import paging

    monkeypatch.setenv("MODAL_IS_REMOTE", "1")
    monkeypatch.delenv("CLIPPERTV_PREVIEW", raising=False)
    monkeypatch.setenv("ONCALL_URL", "https://example.invalid/fire")
    monkeypatch.setenv("ONCALL_TOKEN", "t")
    monkeypatch.setattr(paging, "_last_paged", {})
    sent: list[dict] = []

    class Resp:
        def raise_for_status(self) -> None:
            pass

    def post(url, *, headers, json, timeout):
        assert headers["Authorization"] == "Bearer t"
        sent.append(json)
        return Resp()

    monkeypatch.setattr(paging.requests, "post", post)
    return sent


def test_only_the_outermost_error_pages(pages):
    with (
        pytest.raises(RuntimeError),
        logs.event("ingest.cron"),
        logs.event("ingest.run"),
    ):
        with logs.event("ingest.user"):
            logs.fail("Clipper refused the login", kind="auth")
        raise RuntimeError("db down")
    [page] = pages
    assert '"event": "ingest.cron"' in page["text"]
    assert "db down" in page["text"]


def test_an_ok_event_with_an_error_inside_pages(pages):
    with logs.event("request", route="/settings"):
        logs.error("spawn.failed", function="rebuild")
    [page] = pages
    assert '"alerts": [\n  "spawn.failed"\n ]' in page["text"]


def test_an_error_deep_inside_pages_through_the_outermost_event(pages):
    with logs.event("ingest.cron"), logs.event("ingest.run"):
        for _ in range(2):
            with logs.event("ingest.user"):
                logs.error("clipper.day_full", day="2026-12-01")
    [page] = pages
    assert '"event": "ingest.cron"' in page["text"]
    assert page["text"].count("clipper.day_full") == 1


def test_the_same_error_pages_once_an_hour(pages):
    from clippertv import paging

    line = {"event": "rebuild", "error": {"type": "ValueError"}}
    assert paging.page(line, now=0)
    assert not paging.page(line, now=600)
    assert paging.page({"event": "rebuild", "error": {"type": "KeyError"}}, now=600)
    assert paging.page(line, now=3601)
    assert len(pages) == 3


def test_nothing_pages_outside_production(pages, monkeypatch):
    monkeypatch.setenv("CLIPPERTV_PREVIEW", "1")
    with pytest.raises(ValueError), logs.event("request"):
        raise ValueError("boom")
    monkeypatch.delenv("CLIPPERTV_PREVIEW")
    monkeypatch.delenv("MODAL_IS_REMOTE")
    logs.error("auth.misconfigured")
    assert pages == []


def test_a_crashed_request_pages_but_a_404_does_not(pages, events):
    client = TestClient(_app(), raise_server_exceptions=False)
    client.get("/missing")
    client.get("/boom")
    [page] = pages
    assert '"route": "/boom"' in page["text"]
