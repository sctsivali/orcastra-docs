"""Vault's HTTP API on this host's loopback port.

Unseal keys and tokens travel in request bodies and headers. A `docker compose exec` argument or
`-e VAULT_TOKEN=...` flag would sit in a process argument list that every local user can read
with `ps`, on the host and inside the container alike.
"""
import json
import os
import time
import urllib.error
import urllib.request

from orcastra_core.errors import VaultError

from . import templates

DEFAULT_PORT = 8200
TIMEOUT = 20.0


def port(ctx) -> int:
    """The loopback port compose publishes: the flag, else .env, else the default."""
    flag = getattr(ctx.flags, "vault_host_port", None)
    if flag:
        return int(flag)
    if os.path.exists(ctx.env_path):
        with open(ctx.env_path, encoding="utf-8") as fh:
            value = templates.get_env_value(fh.read(), "VAULT_HOST_PORT")
        if value and value.isdigit():
            return int(value)
    return DEFAULT_PORT


def call(ctx, method, path, *, token=None, body=None, timeout=TIMEOUT):
    """(status, parsed JSON or {}) for one request; a connection failure is status 0."""
    url = f"http://127.0.0.1:{port(ctx)}/v1/{path.lstrip('/')}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    # Vault takes a PATCH only as a JSON merge patch.
    req.add_header("Content-Type", "application/merge-patch+json" if method == "PATCH" else "application/json")
    if token:
        req.add_header("X-Vault-Token", token)
    # The proxy environment of the operator's shell must not route a loopback call elsewhere.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b""
        status = exc.code
    except (urllib.error.URLError, OSError):
        return 0, {}
    try:
        return status, (json.loads(raw) if raw else {})
    except ValueError:
        return status, {}


def errors_of(payload) -> str:
    return "; ".join(str(e) for e in (payload or {}).get("errors") or [])[:400]


def require(ctx, method, path, *, token=None, body=None, what=None, tolerate=None):
    """Like `call`, raising VaultError unless the answer is 2xx, or the error text contains
    `tolerate` (an idempotent "already exists" answer)."""
    status, payload = call(ctx, method, path, token=token, body=body)
    if 200 <= status < 300:
        return payload
    text = errors_of(payload)
    if tolerate and tolerate in text.lower():
        return payload
    raise VaultError(f"Vault refused {what or path} (HTTP {status}).",
                     remediation=text or "Check the vault container: docker compose logs vault")


def wait_active(ctx, timeout=60.0, interval=1.0) -> bool:
    """True once sys/health answers 200, the unsealed active node. Raft elects itself leader a
    moment after the last key share, and a write before that fails with HTTP 500."""
    deadline = time.monotonic() + timeout
    while True:
        if call(ctx, "GET", "sys/health")[0] == 200:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def lookup_self(ctx, token):
    """The token's own record, or None when Vault does not accept it."""
    status, payload = call(ctx, "GET", "auth/token/lookup-self", token=token)
    return payload.get("data") if status == 200 else None


def is_root(ctx, token) -> bool:
    data = lookup_self(ctx, token)
    return bool(data) and "root" in (data.get("policies") or [])
