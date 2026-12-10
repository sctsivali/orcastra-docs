"""Phase 12 - verify the deployment end to end (non-destructive)."""
from urllib.parse import urljoin, urlsplit

from ..dockerutil import compose_ps, service_state, edge_get, wait_for
from orcastra_core.errors import VerifyError

TITLE = "Verify deployment"

_SERVICES = ["postgres", "redis", "vault", "backend", "frontend", "nginx"]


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

    for ok, what, got in _edge_checks(ctx, get=edge_get):
        ctx.log.detail(f"  {'✓' if ok else '✗'} {what}: {got}")
        if not ok:
            problems.append(f"{what}: {got}")

    if not _san_coherent(ctx):
        problems.append("server cert SAN does not match the configured host")

    if problems:
        raise VerifyError("verification found problems: " + "; ".join(problems),
                          remediation="Inspect: docker compose -p %s logs ; "
                                      "re-run with --repair." % ctx.project)

    ctx.log.ok("All services healthy; HTTPS sign-in served; cert SAN coherent.")
    ctx.log.info("Final manual check: sign in and open Administration -> Audit Log -> "
                 "Verify Integrity (expect an intact chain).")


def _edge_checks(ctx, get):
    """What a browser opening the dashboard address gets while signed out, asked of this host's
    own nginx with that address as the Host header: the sign-in page, the certificate status call
    the page makes, and the redirect from any other page. Returns (ok, what, got) per check.

    important: the redirect is read, never followed. Followed, a signed-out page sent to
    http://localhost:6969 (the SSH-tunnel defect) ends in nginx's 400 for plain HTTP on the TLS
    port, and any answer below 500 used to pass as "sign-in served"."""
    base = ctx.base_url.rstrip("/")
    signin = base + "/auth/signin"
    edge = f"https://{ctx.edge_host}:{ctx.https_port}"
    host = urlsplit(base).netloc
    page = get(edge + "/auth/signin", host=host, timeout=8)
    if page is None:
        return [(False, f"HTTPS edge {edge}", "no answer")]
    status = get(edge + "/api/v1/auth/cert-status", host=host, timeout=8)
    root = get(edge + "/", host=host, timeout=8)
    redirected, landing = _signin_redirect(base, root)
    return [
        (page.status == 200 and page.content_type.startswith("text/html"),
         f"sign-in page {signin}", f"HTTP {page.status} {page.content_type or 'no content type'}"),
        (status is not None and status.status == 200,
         "certificate status call", f"HTTP {status.status}" if status else "no answer"),
        (redirected, f"signed-out visit to {base}/",
         landing if redirected else f"{landing}, expected a redirect to {signin}"),
    ]


def _signin_redirect(base, root):
    """(True, where) when `root` redirects to the sign-in page on `base`'s own origin."""
    if root is None:
        return False, "no answer"
    if not (300 <= root.status < 400 and root.location):
        return False, f"HTTP {root.status}"
    try:
        target = urljoin(base + "/", root.location)
        path = urlsplit(target).path
    except ValueError:
        return False, f"sent to {root.location!r}"
    want = _origin(base)
    return want is not None and _origin(target) == want and path == "/auth/signin", f"sent to {target}"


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
