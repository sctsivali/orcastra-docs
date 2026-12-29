"""Phase 10 - Authentik on orca-authentik (docs/deployment/vm1-authentik.md).

Pinned compose, then everything the guide does by hand in the UI, through the API:
akadmin password and email, the role groups, the OAuth2 provider with a dedicated
signing key, the application with the exact slug the issuer depends on, and a
least-privilege role-sync service account for the CMP backend."""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

from orcastra_core.errors import InstallError
from orcastra_core.retry import wait_until

from .. import authentik_api as A
from .. import bundled, compose
from .. import topology as T
from ..httpapi import Client, HttpError
from ..secrets import alnum

TITLE = "Authentik: deploy and configure SSO"

DIR = f"{T.REMOTE_DIR}/authentik"
# important: .env names a step's tag before that version has started, so a step under way is recorded
# here. Without it a run that stopped half way resumes one series too late and skips its migrations.
STEP_MARK = "authentik_step"


def _env(ctx, tag: str) -> str:
    s = ctx.secrets
    return ("# Managed by orcastra-full\n"
            f"AUTHENTIK_TAG={tag}\n"
            f"PG_PASS={s.get('authentik_pg_pass')}\n"
            f"AUTHENTIK_SECRET_KEY={s.get('authentik_secret_key')}\n"
            "AUTHENTIK_ERROR_REPORTING__ENABLED=false\n"
            # only the tunnel connector in orca-cmp and this host may set X-Forwarded-*: the
            # default (every private range) let any LAN client choose its own address
            f"AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS=127.0.0.0/8,::1/128,{ctx.ip('cmp')}/32,"
            f"{ctx.bridge_gateway}/32\n"
            # The address browsers reach authentik on. Required from 2026.11 for an automated
            # install; set now so the move to that series is only a pin change.
            f"AUTHENTIK_WEB__BASE_URL={ctx.public_url('authentik')}\n"
            "COMPOSE_PORT_HTTP=9000\n")


def _series(tag: str) -> Tuple[int, int]:
    parts = tag.strip().split(".")
    try:
        return int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        raise InstallError(f"Unreadable authentik version {tag!r} in {DIR}/.env.") from None


def upgrade_steps(current: Optional[str], target: str) -> List[str]:
    """The tags to run, in order, to take an install from `current` (None: none yet) to `target`.

    One step per release series in between, each at its newest patch (T.AUTHENTIK_SERIES), since
    authentik migrates one series at a time. A downgrade, or an install older than the oldest
    series listed, is refused rather than guessed at.
    """
    if not current:
        return [target]
    have, want = _series(current), _series(target)
    if have > want:
        raise InstallError(f"authentik {current} is newer than this installer's {target}; refusing to downgrade.",
                           remediation="Use the installer release that matches the running authentik.")
    if have == want:
        return [target]
    oldest = _series(T.AUTHENTIK_SERIES[0])
    if have < oldest:
        raise InstallError(f"authentik {current} is older than {T.AUTHENTIK_SERIES[0]}, the oldest series "
                           "this installer can step from.",
                           remediation=f"Upgrade authentik to {T.AUTHENTIK_SERIES[0]} first, then re-run.")
    steps = [tag for tag in T.AUTHENTIK_SERIES if have < _series(tag) < want]
    return steps + [target]


def _running_tag(ctx, r) -> Optional[str]:
    """The version the database is at: the tag in .env, unless the step to that tag never came up."""
    out = r.run(f"sed -n 's/^AUTHENTIK_TAG=//p' {DIR}/.env 2>/dev/null", check=False).out.strip()
    tag = out.splitlines()[-1].strip() if out else None
    step = ctx.state.artifact(STEP_MARK) or {}
    return step["from"] if tag and step.get("to") == tag else tag


def _backup(r, current: str, target: str) -> str:
    """A database dump before the first step, kept beside the deployment (0600).

    A run that stopped half way may have left the database down, so it is started first."""
    path = f"{DIR}/backups/authentik-{current}-before-{target}-$(date -u +%Y%m%dT%H%M%SZ).sql.gz"
    out = r.run(
        f"install -d -m 0700 {DIR}/backups && umask 077 && f={path} && "
        f"({compose._cd(DIR, 'authentik')} up -d --wait postgresql) && "
        f"{compose._cd(DIR, 'authentik')} exec -T postgresql "
        "sh -c 'pg_dump -U \"$POSTGRES_USER\" \"$POSTGRES_DB\"' | gzip > \"$f.part\" && mv \"$f.part\" \"$f\" && "
        "echo \"$f\"",
        what="back up the authentik database", timeout=1800)
    return (out.out.strip().splitlines() or [path])[-1]


def _images(tags: List[str]) -> List[str]:
    """Every image the steps run: the database's from the compose file, authentik's at each tag."""
    named = re.findall(r"^\s+image: (\S+)", bundled.text("authentik/compose.yml"), re.M)
    fixed = [i for i in named if "$" not in i]
    server = next(i for i in named if "${AUTHENTIK_TAG" in i).split(":${", 1)[0]
    return list(dict.fromkeys(fixed)) + [f"{server}:{tag}" for tag in tags]


def _move_media_to_data(r) -> None:
    """authentik 2025.12 reads its files from /data; the 2025.10 layout kept them in ./media."""
    if not r.ok(f"test -d {DIR}/media && ! test -e {DIR}/data/media"):
        return
    r.run(f"{compose._cd(DIR, 'authentik')} down && install -d -o 1000 -g 1000 -m 0755 {DIR}/data && "
          f"mv {DIR}/media {DIR}/data/media && chown -R 1000:1000 {DIR}/data",
          what="move authentik media under ./data", timeout=600)


def _run_tag(ctx, r, tag: str, *, pull: bool = True) -> bool:
    files = ((f"{DIR}/docker-compose.yml", bundled.text("authentik/compose.yml"), "0644"),
             (f"{DIR}/.env", _env(ctx, tag), "0600"))
    for path, body, mode in files:
        if not r.same_content(path, body):
            r.write(path, body, mode=mode)
    digest = compose.config_hash(body for _, body, _ in files)
    changed = compose.needs_recreate(ctx, "authentik", digest)
    if pull:
        compose.pull(r, DIR, "authentik", what=f"pull authentik {tag}")
    compose.up(r, DIR, "authentik", recreate=changed)
    compose.wait_healthy(r, DIR, "authentik", ["postgresql", "server", "worker"], timeout=1800)
    probe = Client(f"http://{ctx.ip('authentik')}:9000", timeout=10)
    if not wait_until(lambda: probe.request("GET", "/-/health/ready/", ok=(200, 204))[0] in (200, 204),
                      timeout=1200, interval=5):
        raise InstallError(f"authentik {tag} did not report ready on :9000 within 20 minutes.",
                           remediation="Check `docker compose -p authentik logs server worker` in "
                                       "orca-authentik; the database dump from before the upgrade is in "
                                       f"{DIR}/backups.")
    compose.mark_running(ctx, "authentik", digest)
    return changed


def _deploy(ctx) -> None:
    r = ctx.remote("authentik")
    r.run(f"install -d -m 0755 {DIR} && install -d -o 1000 -g 1000 -m 0755 "
          f"{DIR}/data {DIR}/certs {DIR}/custom-templates", what="authentik dirs")
    target = T.PINS["authentik"]
    current = _running_tag(ctx, r)
    steps = upgrade_steps(current, target)
    stepping = bool(current) and steps != [current]
    if stepping:
        ctx.log.info(f"authentik {current} -> {target} in {len(steps)} step(s): {', '.join(steps)}")
        # Every image first, and no pull after it: a registry that refuses now leaves the running
        # authentik as it is, and one that refuses later cannot stop a step half way.
        compose.pull_images(r, _images(steps), what="pull the authentik images")
        dump = _backup(r, current, target)
        ctx.log.ok(f"authentik database backed up to {dump}")
    changed = False
    for n, tag in enumerate(steps, 1):
        if current and current != tag:
            ctx.state.set_artifact(STEP_MARK, {"from": current, "to": tag})
        if _series(tag) >= T.AUTHENTIK_DATA_SINCE:
            _move_media_to_data(r)
        changed = _run_tag(ctx, r, tag, pull=not stepping) or changed
        ctx.state.drop_artifact(STEP_MARK)
        current = tag
        if len(steps) > 1:
            ctx.log.ok(f"authentik {tag} is up (step {n} of {len(steps)})")
    ctx.log.ok(f"Authentik {target} is up" + (" (containers recreated for new config)" if changed else ""))


def _admin_token(ctx) -> str:
    """Wait for the default blueprints (akadmin, flows, mappings), then open a session."""
    key = alnum(60)
    ctx.log.add_secret(key)
    result = {}

    def attempt() -> bool:
        nonlocal result
        result = A.admin_session(ctx, key, set_password=True)
        return bool(result.get("ok"))
    if not wait_until(attempt, timeout=600, interval=10):
        raise InstallError(f"Could not prepare the akadmin account: {result}",
                           remediation="Check `docker compose -p authentik logs worker` in orca-authentik.")
    if result.get("password_changed"):
        ctx.log.ok("akadmin password and email set")
    c = A.api(ctx, key)
    if not wait_until(lambda: c.get("/core/users/me/") is not None, timeout=120, interval=5):
        raise InstallError("The temporary admin token was not accepted by the Authentik API.")
    if not wait_until(lambda: A._one(c, "/flows/instances/",
                                     slug="default-provider-invalidation-flow") is not None,
                      timeout=600, interval=10):
        raise InstallError("Authentik's default flows did not appear (blueprints still applying?).")
    return key


def run(ctx) -> None:
    _deploy(ctx)
    key = _admin_token(ctx)
    try:
        ids = A.configure(ctx, key)
        ctx.log.ok("Groups role_admin, role_partner, role_tenant (akadmin in role_admin)")
        ctx.log.ok(f"Provider '{A.PROVIDER_NAME}' and application slug {T.ISSUER_SLUG}, "
                   f"redirect {ids['callback']}")
        svc = A.ensure_service_token(ctx, key, ids["groups"])
        A.prove_service_token(ctx, key, svc, ids["groups"])
        ctx.log.ok(f"Role-sync service account {A.SERVICE_USER} with token {A.API_TOKEN} "
                   "(proved: add/remove a user in role_tenant)")
        if "role_admin" not in A.role_groups_of(ctx, key, "akadmin"):
            raise InstallError("akadmin is not in role_admin after configuration.")
    finally:
        try:
            A.drop_admin_session(ctx)
        except (InstallError, HttpError) as exc:
            ctx.log.warn(f"Could not delete the temporary admin token ({exc}); it expires in 45 minutes.")

    doc = A.discovery(ctx)
    if doc.get("issuer") != ctx.issuer:
        raise InstallError(f"OIDC issuer mismatch: Authentik says {doc.get('issuer')}, "
                           f"the CMP will expect {ctx.issuer}.")
    n = A.jwks_count(ctx)
    if n < 1:
        raise InstallError("The provider publishes no signing keys (JWKS is empty).")
    ctx.log.ok(f"OIDC discovery issuer {doc['issuer']} with {n} signing key(s)")
