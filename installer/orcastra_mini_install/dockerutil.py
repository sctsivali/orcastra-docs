"""Docker/compose helpers shared by phases: ps parsing, health polling, log tailing,
and an unverified-TLS HTTP probe for the self-signed edge."""
import json
import ssl
import time
import urllib.error
import urllib.request
from collections import namedtuple


def compose_ps(ctx):
    """Return a list of per-service dicts from `docker compose ps --format json`. Handles
    both the JSON-lines and JSON-array shapes different compose versions emit."""
    res = ctx.proc.run(ctx.compose_argv("ps", "--format", "json"))
    if not res.ok or not res.out.strip():
        return []
    out = res.out.strip()
    rows = []
    try:
        parsed = json.loads(out)
        rows = parsed if isinstance(parsed, list) else [parsed]
    except ValueError:
        for line in out.splitlines():
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
    return rows


def service_state(rows, service):
    """Return (state, health) for a service name, or (None, None)."""
    for r in rows:
        if r.get("Service") == service or r.get("Name", "").endswith("-" + service):
            return r.get("State"), (r.get("Health") or "")
    return None, None


def tail_logs(ctx, service, lines=50):
    res = ctx.proc.run(ctx.compose_argv("logs", "--no-color", "--tail", str(lines), service))
    return res.combined.strip()


EdgeAnswer = namedtuple("EdgeAnswer", "status location content_type")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Hand a 3xx back to the caller as an HTTPError: where the edge points a browser is what
    gets checked, and following it would report whatever answers there instead. The 3xx hooks
    themselves step aside, because the stock ones parse Location first and turn a malformed
    one into "no answer"."""

    def http_error_302(self, req, fp, code, msg, headers):
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def edge_get(url, host=None, timeout=5):
    """GET a (possibly self-signed) HTTPS URL on this host's edge, never following a redirect.

    `host` is the Host header to send, so the edge answers as it would a browser at that address.
    No proxy from the environment is used: the edge is local. Returns an EdgeAnswer, or None when
    nothing answered."""
    tls = ssl.create_default_context()
    tls.check_hostname = False
    tls.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPSHandler(context=tls), _NoRedirect)
    req = urllib.request.Request(url, method="GET", headers={"Host": host} if host else {})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return _answer(resp.status, resp.headers)
    except urllib.error.HTTPError as exc:
        with exc:
            return _answer(exc.code, exc.headers)
    except Exception:
        return None


def _answer(status, headers):
    return EdgeAnswer(status, headers.get("Location"), (headers.get("Content-Type") or "").lower())


def http_probe(url, timeout=5):
    """The status code the edge gave for `url` (a redirect is not followed), or None."""
    answer = edge_get(url, timeout=timeout)
    return answer.status if answer else None


def wait_for(ctx, predicate, *, timeout, interval=5, what="condition"):
    """Poll `predicate()` until truthy or timeout. Returns the last truthy value or None.
    (Runs inside the installer process; ordinary time.sleep is fine here.)"""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    return last if last else None
