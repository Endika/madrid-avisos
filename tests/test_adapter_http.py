import json
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from madrid_avisos.adapters.http import Response, UrllibTransport


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        seen = {
            "method": self.command,
            "headers": dict(self.headers.items()),
            "body": self.rfile.read(length).decode(),
        }
        status, extra = {
            "/cookie": (200, {"Set-Cookie": "sid=abc"}),
            "/redirect": (302, {"Location": "/echo"}),
            "/missing": (404, {"X-Reason": "gone"}),
        }.get(self.path, (200, {}))
        body = json.dumps(seen).encode() if self.path == "/echo" else b"nope"
        self.send_response(status)
        for name, value in extra.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = _answer


@pytest.fixture
def base() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    ).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_a_request_sends_its_method_headers_and_body(base):
    res = UrllibTransport().request("PUT", f"{base}/echo", headers={"X-Mine": "1"}, body=b"data")

    seen = json.loads(res.body)
    assert (res.status, seen["method"], seen["body"]) == (200, "PUT", "data")
    assert seen["headers"]["X-Mine"] == "1"
    assert res.headers["Content-Length"] == str(len(res.body))


def test_cookies_are_sent_back_on_later_calls(base):
    transport = UrllibTransport()
    transport.request("GET", f"{base}/cookie", headers={})

    res = transport.request("GET", f"{base}/echo", headers={})

    assert json.loads(res.body)["headers"]["Cookie"] == "sid=abc"


def test_a_redirect_is_returned_not_followed(base):
    res = UrllibTransport().request("GET", f"{base}/redirect", headers={})

    assert (res.status, res.headers["Location"], res.body) == (302, "/echo", b"nope")


@pytest.mark.parametrize(("given", "timeout"), [({}, 30), ({"timeout": 5}, 5)])
def test_every_call_has_a_timeout(base, monkeypatch, given, timeout):
    asked = []
    real = urllib.request.OpenerDirector.open

    def spy(self, fullurl, data=None, timeout=None):
        asked.append(timeout)
        return real(self, fullurl, data, timeout)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", spy)

    UrllibTransport(**given).request("GET", f"{base}/echo", headers={})

    assert asked == [timeout]


def test_a_body_that_is_not_utf8_is_read_with_replacement_characters():
    assert Response(200, b"ok \xff").text() == "ok �"
