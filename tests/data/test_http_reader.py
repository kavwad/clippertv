"""Reads over Turso's HTTP API, against a stand-in server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import libsql
import pytest

from clippertv.data.db import Database
from clippertv.data.http_reader import HttpReader


@pytest.fixture
def turso():
    """A server that answers with ``server.answer`` and keeps what it was sent."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            server.sent.append((self.path, self.headers["Authorization"], body))
            status = server.statuses.pop(0) if server.statuses else 200
            out = json.dumps({"results": [server.answer]}).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.sent, server.statuses, server.answer = [], [], None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    reader = HttpReader("libsql://db.example", "secret")
    reader._url = f"http://127.0.0.1:{server.server_port}/v2/pipeline"
    reader._session.mount("http://", reader._session.get_adapter("https://x"))
    yield server, reader
    server.shutdown()


def _ok(*rows):
    return {"type": "ok", "response": {"type": "execute", "result": {"rows": rows}}}


def test_values_go_and_come_back_as_python_ones(turso):
    server, reader = turso
    server.answer = _ok(
        [
            {"type": "text", "value": "é"},
            {"type": "integer", "value": "9007199254740993"},
            {"type": "float", "value": 2.5},
            {"type": "null"},
            {"type": "blob", "base64": "aGk"},
        ]
    )
    rows = reader("SELECT ?, ?, ?, ?", ["a", 7, 1.5, None])
    assert rows == [("é", 9007199254740993, 2.5, None, b"hi")]
    [(path, auth, body)] = server.sent
    assert (path, auth) == ("/v2/pipeline", "Bearer secret")
    assert json.loads(body)["requests"][0]["stmt"]["args"] == [
        {"type": "text", "value": "a"},
        {"type": "integer", "value": "7"},
        {"type": "float", "value": 1.5},
        {"type": "null"},
    ]


def test_a_refused_statement_raises(turso):
    server, reader = turso
    server.answer = {"type": "error", "error": {"message": "no such table: x"}}
    with pytest.raises(ValueError, match="no such table"):
        reader("SELECT * FROM x")


def test_a_passing_server_error_is_retried(turso):
    server, reader = turso
    server.answer, server.statuses = _ok([{"type": "integer", "value": "1"}]), [503]
    assert reader("SELECT 1") == [(1,)]
    assert len(server.sent) == 2


def test_only_reads_outside_a_transaction_use_the_reader():
    seen = []

    def reader(sql, _params):
        seen.append(sql)
        return [("http",)]

    db = Database(lambda: libsql.connect(":memory:"))
    db.reader = reader
    with db.transaction():
        db.execute("CREATE TABLE t (x)")
        db.execute("INSERT INTO t VALUES ('mine')")
        # Its own uncommitted rows, which another connection can't see.
        assert db.execute("SELECT x FROM t").fetchone() == ("mine",)
    assert seen == []
    assert db.execute("SELECT x FROM t").fetchone() == ("http",)
