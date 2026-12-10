"""Phase 12 - verify the deployment end to end (non-destructive)."""
import ipaddress
from urllib.parse import urljoin, urlsplit

from ..dockerutil import compose_ps, service_state, edge_get, wait_for
from orcastra_core.errors import VerifyError

TITLE = "Verify deployment"

_SERVICES = ["postgres", "redis", "vault", "backend", "frontend", "nginx"]

# Mini releases whose frontend sends a signed-out visitor on a loopback address (an SSH tunnel)
# to plain http://, which nginx answers 400 on the TLS port. Later releases keep the scheme.
_LOOPBACK_HTTP_RELEASES = ("1.0.0",)


def _all_healthy(ctx):
    rows = compose_ps(ctx)
    for svc in _SERVICES:
        state, health = service_state(rows, svc)
        if svc == "vault":
            if state != "running":
                return False
        elif state != "running" or health not in ("healthy", ""):
            return False
    return True


def run(ctx):
    if ctx.dry_run:
        ctx.log.detail("[dry-run] would verify health, HTTPS sign-in, and cert SAN.")
        return

    problems = []
    # The backend re-enters its start grace after the phase-11 recreate, so poll rather than
    # snapshot (its start_period is 120s in the compose healthcheck).
    ctx.log.info("Waiting for all services to settle ...")
    wait_for(ctx, lambda: _all_healthy(ctx), timeout=180, interval=5)
    rows = compose_ps(ctx)
    for svc in _SERVICES:
        state, health = service_state(rows, svc)
        if svc == "vault":
            ok = state == "running"  # vault has no healthcheck; running + unsealed is enough
        else:
            ok = state == "running" and (health in ("healthy", ""))
        mark = "✓" if ok else "✗"
        ctx.log.detail(f"  {mark} {svc}: state={state} health={health or 'n/a'}")
        if not ok:
            problems.append(f"{svc} ({state}/{health})")

    known = []
    for state, what, got in _edge_checks(ctx, get=edge_get):
        if state == "known":
            issue = _loopback_http_issue(ctx)
            ctx.log.warn(f"{what}: {got}")
            ctx.log.warn(issue)
            known.append(issue)
            continue
        ctx.log.detail(f"  {'✓' if state == 'ok' else '✗'} {what}: {got}")
        if state == "fail":
            problems.append(f"{what}: {got}")

    if not _san_coherent(ctx):
        problems.append("server cert SAN does not match the configured host")

    if problems:
        raise VerifyError("verification found problems: " + "; ".join(problems),
                          remediation="Inspect: docker compose -p %s logs ; "
                                      "re-run with --repair." % ctx.project)

    # The summary repeats a known issue; a later clean run clears it.
    ctx.state.set_artifact("verify_known_issues", known)
    ctx.log.ok("All services healthy; HTTPS sign-in served; cert SAN coherent."
               + (f" {len(known)} known issue, shown above." if known else ""))
    ctx.log.info("Final manual check: sign in and open Administration -> Audit Log -> "
                 "Verify Integrity (expect an intact chain).")


def _edge_checks(ctx, get):
    """What a browser opening the dashboard address gets while signed out, asked of this host's
    own nginx with that address as the Host header: the sign-in page, the certificate status call
    the page makes, and the redirect from any other page. Returns (state, what, got) per check,
    state "ok", "fail", or "known" for a defect of the deployed release that has a workaround.

    important: the redirect is read, never followed. Followed, a signed-out page sent to
    http://localhost:6969 (the SSH-tunnel defect) ends in nginx's 400 for plain HTTP on the TLS
    port, and any answer below 500 used to pass as "sign-in served"."""
    base = ctx.base_url.rstrip("/")
    signin = base + "/auth/signin"
    edge = f"https://{ctx.edge_host}:{ctx.https_port}"
    host = urlsplit(base).netloc
    page = get(edge + "/auth/signin", host=host, timeout=8)
    if page is None:
        return [("fail", f"HTTPS edge {edge}", "no answer")]
    status = get(edge + "/api/v1/auth/cert-status", host=host, timeout=8)
    root = get(edge + "/", host=host, timeout=8)
    target, landing = _redirect_target(base, root)
    if target and _is_signin(base, target):
        redirect = ("ok", landing)
    elif target and _is_loopback_http(ctx, base, target):
        redirect = ("known", landing)
    else:
        redirect = ("fail", f"{landing}, expected a redirect to {signin}")
    return [
        (_state(page.status == 200 and page.content_type.startswith("text/html")),
         f"sign-in page {signin}", f"HTTP {page.status} {page.content_type or 'no content type'}"),
        (_state(status is not None and status.status == 200),
         "certificate status call", f"HTTP {status.status}" if status else "no answer"),
        (redirect[0], f"signed-out visit to {base}/", redirect[1]),
    ]


def _state(ok):
    return "ok" if ok else "fail"


def _redirect_target(base, root):
    """(absolute target, how to describe it) of a redirect; target is None when there is none."""
    if root is None:
        return None, "no answer"
    if not (300 <= root.status < 400 and root.location):
        return None, f"HTTP {root.status}"
    try:
        target = urljoin(base + "/", root.location)
    except ValueError:
        return None, f"sent to {root.location!r}"
    return target, f"sent to {target}"


def _is_signin(base, target):
    """`target` is the sign-in page on `base`'s own scheme, host and port."""
    want = _origin(base)
    return want is not None and _origin(target) == want and _path(target) == "/auth/signin"


def _is_loopback_http(ctx, base, target):
    """The Mini 1.0.0 tunnel defect exactly: the sign-in page on the same loopback host and port,
    over http instead of https, from a release known to do it."""
    want, got = _origin(base), _origin(target)
    return (ctx.cfg.get("image_tag") in _LOOPBACK_HTTP_RELEASES
            and want is not None and want[0] == "https" and _is_loopback(want[1])
            and got == ("http",) + want[1:] and _path(target) == "/auth/signin")


def _loopback_http_issue(ctx):
    signin = ctx.base_url.rstrip("/") + "/auth/signin"
    return (f"Known issue in Mini {ctx.cfg.get('image_tag')}: over an SSH tunnel, a signed-out page "
            f"(a deep link or an expired session) is sent to plain http://, which nginx answers with "
            f"400. Open {signin} and choose Sign In with Certificate. A later Mini release fixes this.")


def _is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _path(url):
    try:
        return urlsplit(url).path
    except ValueError:
        return None


def _origin(url):
    """(scheme, host, port) with the scheme's default port filled in; None when unparseable."""
    try:
        parts = urlsplit(url)
        port = parts.port or {"https": 443, "http": 80}.get(parts.scheme)
    except ValueError:
        return None
    return (parts.scheme, parts.hostname, port) if parts.hostname else None


def _san_coherent(ctx):
    res = ctx.proc.run(["openssl", "x509", "-noout", "-ext", "subjectAltName",
                        "-in", ctx.server_crt])
    if not res.ok:
        return False
    text = res.out.replace(" ", "")
    host = ctx.cfg["host"]
    if ctx.cfg["host_is_ip"]:
        return f"IPAddress:{host}" in text or f"IP:{host}" in text
    return f"DNS:{host}" in text
