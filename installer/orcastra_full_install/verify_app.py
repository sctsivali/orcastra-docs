"""Application checks from where real traffic comes from: the public URLs (through the LXD
forwards, or through Cloudflare in domain mode), the NextAuth sign-in redirect (proves the
frontend reaches the issuer through the hairpin or the public hostname), and calls from
inside the CMP containers to Vault, the Authentik API and the issuer's JWKS with the
credentials the containers actually hold."""
from __future__ import annotations

import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from . import vault_api as V
from . import authentik_api as A
from . import topology as T
from .httpapi import USER_AGENT, Client, HttpError, NoRedirect

Check = Callable[[str, bool, str], None]
FRONTEND = "orcastra-dashboard-frontend"
BACKEND = "orcastra-dashboard-backend"


def _status(url: str) -> int:
    parts = urllib.parse.urlsplit(url)
    base = f"{parts.scheme}://{parts.netloc}"
    try:
        return Client(base, timeout=15).request("GET", parts.path or "/", ok=tuple(range(200, 600)))[0]
    except HttpError as exc:
        return exc.status


def public_urls(ctx, check: Check) -> None:
    cmp, api = ctx.public_url("cmp"), ctx.public_url("api")
    check(f"{cmp}/healthz", _status(cmp + "/healthz") == 200, str(_status(cmp + "/healthz")))
    try:
        body = Client(api, timeout=15).get("/health") or {}
        check(f"{api}/health", body.get("status") == "healthy", str(body.get("status")))
    except HttpError as exc:
        check(f"{api}/health", False, str(exc))
    auth = ctx.public_url("authentik")
    check(f"{auth}/-/health/live/", _status(auth + "/-/health/live/") in (200, 204),
          str(_status(auth + "/-/health/live/")))
    logs = ctx.public_url("logs")
    check(f"{logs}/api/status", _status(logs + "/api/status") in (200, 401), str(_status(logs + "/api/status")))
    try:
        doc = Client(auth, timeout=15).get(f"/application/o/{T.ISSUER_SLUG}/.well-known/openid-configuration")
        check("issuer through the public URL", doc.get("issuer") == ctx.issuer, str(doc.get("issuer")))
    except HttpError as exc:
        check("issuer through the public URL", False, str(exc))


def signin_redirect(ctx, check: Check) -> None:
    """GET csrf, POST signin/authentik, expect a redirect to Authentik's authorize endpoint
    on the public address with our client_id."""
    base = ctx.public_url("cmp")
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)
    opener.addheaders = [("User-Agent", USER_AGENT)]
    try:
        with opener.open(base + "/api/auth/csrf", timeout=20) as resp:
            csrf = json.loads(resp.read().decode())["csrfToken"]
        data = urllib.parse.urlencode({"csrfToken": csrf, "callbackUrl": base + "/", "json": "true"}).encode()
        req = urllib.request.Request(base + "/api/auth/signin/authentik", data=data, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with opener.open(req, timeout=30) as resp:
                target = json.loads(resp.read().decode() or "{}").get("url", "")
        except urllib.error.HTTPError as exc:
            target = exc.headers.get("Location", "")
    except (OSError, ValueError, KeyError) as exc:
        check("sign-in redirects to Authentik", False, str(exc)[:200])
        return
    want = ctx.public_url("authentik") + "/application/o/authorize/"
    ok = target.startswith(want) and urllib.parse.quote(ctx.secrets.get("oidc_client_id")) in target
    check("sign-in redirects to Authentik authorize (frontend reached the issuer)", ok, target[:160])
    if ok:
        answer = authorize_answer(opener, target)
        check("Authentik accepts the sign-in request and asks the user to log in",
              answer.startswith("login"), answer[:200])


def authorize_answer(opener, target: str) -> str:
    """What Authentik does with the CMP's authorize request from a browser without a session:
    "login ..." when it sends the browser to its login flow, "refused ..." when it sends the
    request straight back with an error (a provider that does not allow the grant, a redirect URI
    it does not know)."""
    try:
        with opener.open(target, timeout=30) as resp:
            location, status = resp.headers.get("Location", ""), resp.status
    except urllib.error.HTTPError as exc:
        location, status = exc.headers.get("Location", ""), exc.code
    except OSError as exc:
        return f"unreachable: {exc}"
    query = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
    if "error" in query:
        return f"refused: {query['error'][0]} {query.get('error_description', [''])[0]}".strip()
    if "/if/flow/" in location or "/flows/" in location:
        return f"login ({status} to {urllib.parse.urlparse(location).path})"
    return f"unexpected answer {status} {location[:120]}"


_PY = ("import json,os,ssl,urllib.request as u;"
       "r=u.Request({url},headers={headers});r.add_header('User-Agent','" + USER_AGENT + "');"
       "print(json.dumps(json.load(u.urlopen(r,timeout=10,context={tls}))))")
# The Vault probe trusts what the backend trusts: the CA its own VAULT_CACERT names, if any.
VAULT_TLS = ("ssl.create_default_context(cafile=os.environ['VAULT_CACERT']) "
             "if os.environ.get('VAULT_CACERT') else None")


def _in_container(ctx, container: str, url_expr: str, headers_expr: str = "{}", tls_expr: str = "None") -> dict:
    code = _PY.format(url=url_expr, headers=headers_expr, tls=tls_expr)
    res = ctx.remote("cmp").run(f"docker exec {container} python3 -c {json.dumps(code)}",
                                check=False, timeout=60)
    if not res.ok:
        raise RuntimeError((res.err or res.out).strip()[-200:])
    return json.loads(res.out.strip().splitlines()[-1])


def from_containers(ctx, check: Check) -> None:
    path = "the public URL" if ctx.domain_mode else "the hairpin"
    try:
        d = _in_container(ctx, BACKEND, "os.environ['VAULT_ADDR']+'/v1/auth/token/lookup-self'",
                          "{'X-Vault-Token':os.environ['VAULT_TOKEN']}", tls_expr=VAULT_TLS)
        scheme = "https, certificate verified" if V.uses_tls(ctx) else "http"
        check("backend -> Vault with its token", "orcastra-policy" in d["data"]["policies"],
              f"{d['data'].get('display_name', '')}, {scheme}")
    except Exception as exc:  # noqa: BLE001 - reported as a failed check
        check("backend -> Vault with its token", False, str(exc))
    try:
        d = _in_container(ctx, BACKEND,
                          "os.environ['AUTHENTIK_API_URL']+'/api/v3/core/groups/?name=role_admin'",
                          "{'Authorization':'Bearer '+os.environ['AUTHENTIK_API_TOKEN']}")
        check("backend -> Authentik API with the role-sync token", d.get("results", [{}])[0].get("name") == "role_admin",
              str(len(d.get("results", []))) + " result(s)")
    except Exception as exc:  # noqa: BLE001
        check("backend -> Authentik API with the role-sync token", False, str(exc))
    try:
        d = _in_container(ctx, BACKEND, "os.environ['AUTHENTIK_ISSUER']+'jwks/'")
        check(f"backend -> issuer JWKS through {path}", len(d.get("keys", [])) > 0,
              f"{len(d.get('keys', []))} key(s)")
    except Exception as exc:  # noqa: BLE001
        check(f"backend -> issuer JWKS through {path}", False, str(exc))
    res = ctx.remote("cmp").run(
        f"docker exec {FRONTEND} node -e \"fetch(process.env.AUTHENTIK_ISSUER+'.well-known/openid-configuration')"
        ".then(r=>r.json()).then(j=>console.log(j.issuer)).catch(e=>{{console.error(e.message);process.exit(1)}})\"",
        check=False, timeout=60)
    check(f"frontend -> issuer discovery through {path}", res.ok and res.out.strip() == ctx.issuer,
          (res.out or res.err).strip()[-160:])
    # From the backend: the Fluent Bit release image is distroless from CMP 1.0.3 (no curl), and
    # the backend is what reads these counters for Host Health anyway.
    res = ctx.remote("cmp").run(
        f"docker exec {BACKEND} python -c \"import urllib.request;"
        "print(urllib.request.urlopen('http://fluent-bit:2020/api/v1/health',timeout=10).read().decode()[:60])\"",
        check=False, timeout=30)
    check("CMP Fluent Bit healthy", res.ok, res.out.strip()[:60])


def tunnel(ctx, check: Check) -> None:
    from .phases.p12b_tunnel import METRICS
    ok = ctx.remote("cmp").ok(f"curl -fsS -o /dev/null http://{METRICS}/ready")
    check("Cloudflare Tunnel connector connected", ok, "ready" if ok else "not ready")


def all_checks(ctx, check: Check) -> None:
    if ctx.domain_mode:
        tunnel(ctx, check)
    public_urls(ctx, check)
    signin_redirect(ctx, check)
    from_containers(ctx, check)
