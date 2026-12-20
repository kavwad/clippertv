"""Wide events: one structured line per unit of work (clippertv.logs)."""

import json
import logging

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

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
