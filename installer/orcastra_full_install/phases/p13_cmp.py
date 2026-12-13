"""Phase 13 - Orcastra CMP on orca-cmp (docs/deployment/vm4-dashboard.md).

The release compose ships inside the installer (the application repository is private,
so the guide's curl of it fails) and is checked against its published sha256. A small
override adds the logging CA mount that the guide's Fluent Bit config needs. The hairpin
rule that lets containers reach the Authentik issuer on the host address is already in
place from the firewall phase, so the first OIDC discovery succeeds."""
from __future__ import annotations

from orcastra_core.errors import InstallError

from .. import _blocks, bundled, cmp_render, compose, pki
from .. import topology as T

TITLE = "Orcastra CMP: deploy backend, frontend, Postgres, Redis, Fluent Bit"

DIR = f"{T.REMOTE_DIR}/cmp"
FILE = "docker-compose.prod.yml"
OVERRIDE = "docker-compose.orcastra.yml"
FILES = f"{FILE} -f {OVERRIDE}"   # used as `-f {FILES}`
CA = "config/fluent-bit/orcastra-logging-ca.pem"
SERVICES = ["postgres", "redis", "backend", "frontend", "fluent-bit"]


def files(ctx):
    ver = ctx.values["CMP_VERSION"]
    comp = bundled.text_sha256(f"cmp/{ver}/{FILE}", T.CMP_COMPOSE_SHA256[ver])
    return [
        (FILE, comp, "0644", "root:root"),
        (OVERRIDE, bundled.text("cmp/docker-compose.orcastra.yml"), "0644", "root:root"),
        (CA, pki.read(f"{ctx.pki_dir}/root-ca.pem"), "0644", "1000:1000"),
        (".env", cmp_render.env(ctx), "0600", "root:root"),
        ("config/fluent-bit/fluent-bit.conf", _blocks.CMP_FLUENTBIT_CONF, "0644", "1000:1000"),
        ("config/fluent-bit/parsers.conf", _blocks.CMP_FLUENTBIT_PARSERS, "0644", "1000:1000"),
        ("config/fluent-bit/parse_json.lua", bundled.text("fluent-bit/parse_json.lua"), "0644", "1000:1000"),
    ] + _vault_ca(ctx)


def _vault_ca(ctx):
    """The CA behind Vault's TLS listener, for VAULT_CACERT (cmp_render); none while Vault is http."""
    if not T.cmp_trusts_vault_tls(ctx.values["CMP_VERSION"]):
        return []
    from .. import vault_api as V
    return [(cmp_render.VAULT_CA_FILE, pki.read(V.tls_ca_path(ctx)), "0644", "1000:1000")]


def run(ctx) -> None:
    r = ctx.remote("cmp")
    # the backend runs as uid 1000 and writes node display names into ./config and
    # uploads into /var/orcastra/uploads (both unwritable is a known silent failure)
    r.run(f"install -d -m 0755 {DIR} && install -d -o 1000 -g 1000 -m 0755 {DIR}/config "
          f"{DIR}/config/fluent-bit && install -d -o 1000 -g 1000 -m 0750 /var/orcastra/uploads",
          what="cmp dirs")
    rendered = files(ctx)
    for rel, body, mode, owner in rendered:
        path = f"{DIR}/{rel}"
        if not r.same_content(path, body):
            r.write(path, body, mode=mode, owner=owner)
    digest = compose.config_hash(body for _, body, _, _ in rendered)
    changed = compose.needs_recreate(ctx, "cmp", digest)
    services = r.run(f"cd {DIR} && docker compose -p {T.COMPOSE_PROJECT} -f {FILES} config --services",
                     what="validate compose").out.split()
    if sorted(services) != sorted(SERVICES + ["autoheal"]):
        raise InstallError(f"Unexpected services in the release compose: {services}")
    if getattr(ctx.flags, "no_pull", False):
        wanted = [f"{T.CMP_REGISTRY_REPO}:{part}-{ctx.values['CMP_VERSION']}" for part in ("backend", "frontend")]
        missing = [img for img in wanted
                   if not r.run(f"docker image inspect {img} >/dev/null 2>&1", check=False).ok]
        if missing:
            raise InstallError(f"--no-pull, but orca-cmp has no {', '.join(missing)}.",
                               remediation="Load them first: docker save ... | ssh orca-cmp docker load, then re-run.")
        ctx.log.info("--no-pull: using the CMP images already loaded in orca-cmp")
    else:
        compose.pull(r, DIR, T.COMPOSE_PROJECT, compose_file=FILES, what="pull CMP images")
    compose.up(r, DIR, T.COMPOSE_PROJECT, compose_file=FILES, recreate=changed)
    # Fluent Bit has no container healthcheck from CMP 1.0.3 (distroless image): running is enough,
    # and healthy still counts for an older release compose that has one.
    compose.wait_healthy(r, DIR, T.COMPOSE_PROJECT, SERVICES + ["autoheal"], timeout=900,
                         compose_file=FILES, running_only=["autoheal", "fluent-bit"])
    compose.mark_running(ctx, "cmp", digest)
    ctx.log.ok(f"Orcastra CMP {ctx.values['CMP_VERSION']} is healthy"
               + (" (containers recreated for new config)" if changed else ""))
