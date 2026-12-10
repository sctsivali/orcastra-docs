"""Phase 12 asks the edge what a signed-out browser at the dashboard address gets.

Run:  cd installer && python3 -m unittest tests.test_mini_verify -v
"""
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest import mock

INSTALLER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, INSTALLER)

from orcastra_core.errors import VerifyError                      # noqa: E402
from orcastra_mini_install import dockerutil                      # noqa: E402
from orcastra_mini_install.dockerutil import EdgeAnswer, edge_get  # noqa: E402
from orcastra_mini_install.phases import p12_verify               # noqa: E402

HTML = "text/html; charset=utf-8"


def _ctx(base_url="https://10.0.0.5:6969", edge_host="127.0.0.1", port=6969):
    log = SimpleNamespace(lines=[])
    for level in ("info", "detail", "ok", "warn"):
        setattr(log, level, lambda msg, _level=level: log.lines.append((_level, msg)))
    return SimpleNamespace(base_url=base_url, edge_host=edge_host, https_port=port, dry_run=False,
                           log=log, project="orcastra-mini", cfg={"host": "10.0.0.5", "host_is_ip": True})


class _Edge:
    """Answers per path, the way the Mini frontend and backend answer a signed-out browser."""

    def __init__(self, base="https://10.0.0.5:6969", **overrides):
        self.answers = {
            "/auth/signin": EdgeAnswer(200, None, HTML),
            "/api/v1/auth/cert-status": EdgeAnswer(200, None, "application/json"),
            "/": EdgeAnswer(302, f"{base}/auth/signin?callbackUrl=%2F", ""),
        }
        self.answers.update(overrides)
        self.asked = []

    def __call__(self, url, host=None, timeout=5):
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        self.asked.append((url, host))
        return self.answers.get(path)


def _failed(checks):
    return [f"{what}: {got}" for ok, what, got in checks if not ok]


class EdgeChecks(unittest.TestCase):
    def test_a_working_edge_passes(self):
        edge = _Edge()
        self.assertEqual(_failed(p12_verify._edge_checks(_ctx(), get=edge)), [])

    def test_the_edge_is_asked_as_the_dashboard_address(self):
        edge = _Edge(base="https://localhost:6969")
        p12_verify._edge_checks(_ctx(base_url="https://localhost:6969"), get=edge)
        self.assertTrue(edge.asked)
        for url, host in edge.asked:
            self.assertTrue(url.startswith("https://127.0.0.1:6969/"), url)
            self.assertEqual(host, "localhost:6969")

    def test_a_redirect_to_plain_http_fails(self):
        # The SSH-tunnel defect: every signed-out page went to http://localhost:6969, which the
        # TLS edge answers 400. The old check followed it and accepted the 400.
        edge = _Edge(base="https://localhost:6969",
                     **{"/": EdgeAnswer(302, "http://localhost:6969/auth/signin?callbackUrl=%2F", "")})
        failed = _failed(p12_verify._edge_checks(_ctx(base_url="https://localhost:6969"), get=edge))
        self.assertEqual(len(failed), 1, failed)
        self.assertIn("http://localhost:6969/auth/signin", failed[0])
        self.assertIn("https://localhost:6969/auth/signin", failed[0])

    def test_a_redirect_to_another_address_fails(self):
        edge = _Edge(**{"/": EdgeAnswer(302, "https://10.0.0.5:7000/auth/signin", "")})
        self.assertEqual(len(_failed(p12_verify._edge_checks(_ctx(), get=edge))), 1)

    def test_a_redirect_to_another_page_fails(self):
        edge = _Edge(**{"/": EdgeAnswer(302, "https://10.0.0.5:6969/auth/error", "")})
        self.assertEqual(len(_failed(p12_verify._edge_checks(_ctx(), get=edge))), 1)

    def test_a_relative_redirect_resolves_on_the_dashboard_address(self):
        edge = _Edge(**{"/": EdgeAnswer(307, "/auth/signin?callbackUrl=%2F", "")})
        self.assertEqual(_failed(p12_verify._edge_checks(_ctx(), get=edge)), [])

    def test_the_default_https_port_matches_an_explicit_443(self):
        base = "https://mini.example.com:443"
        edge = _Edge(**{"/": EdgeAnswer(302, "https://mini.example.com/auth/signin", "")})
        self.assertEqual(_failed(p12_verify._edge_checks(_ctx(base_url=base, port=443), get=edge)), [])

    def test_the_host_is_compared_without_case(self):
        edge = _Edge(**{"/": EdgeAnswer(302, "https://MINI.example.com:6969/auth/signin", "")})
        ctx = _ctx(base_url="https://mini.example.com:6969")
        self.assertEqual(_failed(p12_verify._edge_checks(ctx, get=edge)), [])

    def test_a_page_served_without_a_redirect_fails(self):
        edge = _Edge(**{"/": EdgeAnswer(200, None, HTML)})
        failed = _failed(p12_verify._edge_checks(_ctx(), get=edge))
        self.assertEqual(len(failed), 1)
        self.assertIn("HTTP 200", failed[0])

    def test_a_sign_in_page_error_fails(self):
        for answer in (EdgeAnswer(400, None, "text/html"), EdgeAnswer(502, None, "text/html"),
                       EdgeAnswer(404, None, HTML), EdgeAnswer(200, None, "application/json")):
            with self.subTest(answer=answer):
                edge = _Edge(**{"/auth/signin": answer})
                failed = _failed(p12_verify._edge_checks(_ctx(), get=edge))
                self.assertEqual(len(failed), 1, failed)
                self.assertIn(f"HTTP {answer.status}", failed[0])

    def test_a_failing_status_call_fails(self):
        for answer in (EdgeAnswer(502, None, "text/html"), EdgeAnswer(401, None, "application/json"), None):
            with self.subTest(answer=answer):
                edge = _Edge(**{"/api/v1/auth/cert-status": answer})
                self.assertEqual(len(_failed(p12_verify._edge_checks(_ctx(), get=edge))), 1)

    def test_a_silent_edge_is_one_failure(self):
        edge = _Edge(**{"/auth/signin": None})
        checks = p12_verify._edge_checks(_ctx(), get=edge)
        self.assertEqual(len(checks), 1)
        self.assertFalse(checks[0][0])
        self.assertIn("no answer", checks[0][2])

    def test_an_unparseable_location_fails_without_raising(self):
        edge = _Edge(**{"/": EdgeAnswer(302, "https://[::1/auth/signin", "")})
        failed = _failed(p12_verify._edge_checks(_ctx(), get=edge))
        self.assertEqual(len(failed), 1)
        self.assertIn("https://[::1/auth/signin", failed[0])

    def test_an_unparseable_dashboard_address_never_matches(self):
        # An unbracketed IPv6 host gives an address no parser accepts; an equally unparseable
        # redirect must not count as the same origin.
        base = "https://2001:db8::5:6969"
        edge = _Edge(**{"/": EdgeAnswer(302, "https://evil.example:99999/auth/signin", "")})
        self.assertEqual(len(_failed(p12_verify._edge_checks(_ctx(base_url=base), get=edge))), 1)


class VerifyPhase(unittest.TestCase):
    """run() reports the edge checks next to the service and certificate checks."""

    def _run(self, edge):
        ctx = _ctx()
        with mock.patch.object(p12_verify, "wait_for"), \
             mock.patch.object(p12_verify, "compose_ps", return_value=[]), \
             mock.patch.object(p12_verify, "service_state", return_value=("running", "healthy")), \
             mock.patch.object(p12_verify, "_san_coherent", return_value=True), \
             mock.patch.object(p12_verify, "edge_get", edge):
            p12_verify.run(ctx)
        return ctx

    def test_a_working_edge_verifies(self):
        ctx = self._run(_Edge())
        self.assertIn("ok", [level for level, _ in ctx.log.lines])

    def test_the_tunnel_redirect_defect_stops_the_install(self):
        edge = _Edge(**{"/": EdgeAnswer(302, "http://10.0.0.5:6969/auth/signin?callbackUrl=%2F", "")})
        with self.assertRaises(VerifyError) as caught:
            self._run(edge)
        self.assertIn("http://10.0.0.5:6969/auth/signin", str(caught.exception.message))


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (http.server API)
        self.server.seen.append((self.path, self.headers.get("Host")))
        if self.path == "/":
            self.send_response(302)
            self.send_header("Location", "/landed")
            self.end_headers()
        elif self.path == "/broken":
            self.send_response(302)
            self.send_header("Location", "https://[::1/auth/signin")
            self.end_headers()
        elif self.path == "/landed":
            self.send_response(400)
            self.end_headers()
        else:
            body = b"<html></html>"
            self.send_response(200)
            self.send_header("Content-Type", HTML)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *args):
        pass


class EdgeGet(unittest.TestCase):
    """edge_get against a real listener (plain HTTP: the TLS context is not what is tested)."""

    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.server.seen = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_a_redirect_is_returned_not_followed(self):
        answer = edge_get(self.base + "/", timeout=5)
        self.assertEqual((answer.status, answer.location), (302, "/landed"))
        self.assertEqual([p for p, _ in self.server.seen], ["/"])

    def test_a_location_urllib_cannot_parse_is_still_returned(self):
        answer = edge_get(self.base + "/broken", timeout=5)
        self.assertEqual((answer.status, answer.location), (302, "https://[::1/auth/signin"))

    def test_the_host_header_is_the_one_given(self):
        edge_get(self.base + "/page", host="mini.example.com:6969", timeout=5)
        self.assertEqual(self.server.seen, [("/page", "mini.example.com:6969")])

    def test_the_content_type_is_read(self):
        answer = edge_get(self.base + "/page", timeout=5)
        self.assertEqual((answer.status, answer.content_type), (200, HTML))

    def test_a_proxy_in_the_environment_is_not_used(self):
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9",
                                          "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
                                          "no_proxy": "", "NO_PROXY": ""}):
            answer = edge_get(self.base + "/page", timeout=5)
        self.assertEqual(answer.status, 200)

    def test_nothing_listening_is_none(self):
        self.tearDown()
        self.setUp()  # a fresh listener for tearDown; the old port is closed
        closed = self.base
        self.tearDown()
        self.assertIsNone(edge_get(closed + "/", timeout=2))
        self.setUp()

    def test_http_probe_reports_the_status_the_edge_gave(self):
        # The upgrade check reads a 200 here; a redirect is reported, never followed into a 400.
        self.assertEqual(dockerutil.http_probe(self.base + "/", timeout=5), 302)
        self.assertEqual(dockerutil.http_probe(self.base + "/page", timeout=5), 200)


if __name__ == "__main__":
    unittest.main()
