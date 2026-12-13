"""Phase 10 - Vault init, unseal, and PKI.

Two modes:
  GUIDED (default)  - the unseal keys + root token are shown once and never written to disk;
                      the operator must save them and unseal manually after each reboot.
  CONVENIENCE       - keys + token are persisted to vault-init.json (0600) and an optional
                      systemd unit auto-unseals on boot. Easier, weaker security.

The backend gets a token of its own: the quick-start's policy (only the paths it uses), periodic,
orphaned so revoking the root token leaves it alone, and renewed by the backend itself. The root
token configures Vault and is never written to .env; an install that put it there gets the
scoped token on its next upgrade. Keys and tokens reach Vault over its loopback HTTP port
(vault_http), never through a command line.
"""
import json
import os

from ..dockerutil import compose_ps, service_state, tail_logs, wait_for
from orcastra_core.errors import AbortByUser, VaultError
from orcastra_core.fsutil import atomic_write
from .. import templates
from .. import vault_http as V

POLICY_NAME = "orcastra-mini"
TOKEN_PERIOD = "720h"

TITLE = "Vault init / unseal / PKI"

_CA_CN = "Orcastra Mini CA"


def run(ctx):
    if ctx.dry_run:
        ctx.log.detail("[dry-run] would init/unseal Vault and configure PKI (role 'lxd').")
        return
    if ctx.flags.skip_vault_bootstrap:
        ctx.log.warn("--skip-vault-bootstrap: leaving Vault for manual setup.")
        return

    # Fully-configured re-run? A healthy backend holding its own token needs nothing.
    env_token = _env_token(ctx)
    if env_token and _backend_healthy(ctx) and not V.is_root(ctx, env_token):
        ctx.log.ok("Vault already configured and backend healthy; nothing to do.")
        return

    status = _status(ctx)
    if status is None:
        raise VaultError("Cannot reach Vault to read its status.",
                         remediation="Check the vault container: docker compose logs vault")

    keys_mem, root_mem = None, None
    if not status.get("initialized"):
        keys_mem, root_mem = _init(ctx)
        status = _status(ctx)

    if status.get("sealed", True):
        keys = keys_mem or _acquire_keys(ctx)
        _unseal(ctx, keys)
        status = _status(ctx)
        if status.get("sealed", True):
            raise VaultError("Vault is still sealed after unseal attempts.",
                             remediation="Re-check the unseal keys (need the threshold count).")
    ctx.log.ok("Vault is unsealed.")
    if not V.wait_active(ctx):
        raise VaultError("Vault is unsealed but did not become the active node within a minute.",
                         remediation="Check the vault container: docker compose logs vault")

    # An earlier install left the root token in .env; it configures Vault one last time.
    env_is_root = bool(env_token) and V.is_root(ctx, env_token)
    root = root_mem or (env_token if env_is_root else None) or _acquire_root_token(ctx)
    ctx.log.add_secret(root)
    _setup_pki(ctx, root)

    token = _backend_token(ctx, root, None if env_is_root else env_token)
    if token != env_token:
        _write_env_token(ctx, token)
        ctx.log.info("Wrote the backend's own Vault token to .env; recreating backend ...")
        up = ctx.proc.run(ctx.compose_argv("up", "-d", "backend"), mutating=True, timeout=300)
        if not up.ok:
            raise VaultError("failed to recreate backend", remediation=up.combined[-400:])

    _wait_backend(ctx)
    if ctx.flags.convenience and ctx.flags.auto_unseal_unit:
        _install_auto_unseal_unit(ctx)
    ctx.log.ok("Vault PKI ready (role 'lxd') and backend healthy.")


# -- vault primitives --------------------------------------------------------
def _status(ctx):
    res = ctx.proc.run(ctx.vault_exec_argv(["status", "-format=json"]))
    # `vault status` exits 2 when sealed, but still prints JSON on stdout.
    out = res.out.strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def _init(ctx):
    shares = int(ctx.flags.unseal_shares)
    threshold = int(ctx.flags.unseal_threshold)
    ctx.log.info(f"Initialising Vault ({threshold}-of-{shares} unseal) ...")
    res = ctx.proc.run(ctx.vault_exec_argv(
        ["operator", "init", f"-key-shares={shares}", f"-key-threshold={threshold}", "-format=json"]),
        # important: the answer is every unseal key and the root token, unknown to the redactor
        # until parsed below; without quiet_output they reach install.log in clear.
        mutating=True, timeout=120, quiet_output=True)
    if not res.ok:
        raise VaultError("vault operator init failed.", remediation=res.combined[-400:])
    data = json.loads(res.out)
    keys = data["unseal_keys_b64"]
    root = data["root_token"]
    for k in keys:
        ctx.log.add_secret(k)
    ctx.log.add_secret(root)

    if ctx.flags.convenience:
        payload = json.dumps({"unseal_keys_b64": keys, "root_token": root,
                              "key_threshold": threshold}, indent=2)
        atomic_write(ctx, ctx.vault_keys_path, payload + "\n", mode=0o600, backup=False)
        ctx.log.warn("CONVENIENCE MODE: Vault unseal keys + root token written to "
                     f"{ctx.vault_keys_path} (mode 600).")
        ctx.log.warn("Anyone who can read that file can unseal Vault and mint admin certs. "
                     "Use only on a trusted, disk-encrypted host; delete + rotate to harden.")
    else:
        _present_keys_once(ctx, keys, root, threshold)
    ctx.state.set_artifact("vault_initialized", True)
    return keys, root


def _present_keys_once(ctx, keys, root, threshold):
    print()
    ctx.log.banner("SAVE THESE NOW - shown only once, never written to disk")
    for i, k in enumerate(keys, 1):
        print(f"  Unseal Key {i}: {k}")
    print(f"  Initial Root Token: {root}")
    print(f"  (You need any {threshold} unseal keys to unseal Vault after each reboot.)")
    print()
    if ctx.interactive:
        ctx.prompt.pause("Type ENTER once you have stored these keys somewhere safe and offline:")
    else:
        ctx.log.warn("Non-interactive guided init: capture the keys from the log/console NOW.")


def _unseal(ctx, keys):
    """Feed key shares until Vault opens. A refused share is reported and the next one tried;
    the caller checks the seal afterwards."""
    ctx.log.info("Unsealing Vault ...")
    for k in keys:
        ctx.log.add_secret(k)
        status, state = V.call(ctx, "PUT", "sys/unseal", body={"key": k})
        if status != 200:
            ctx.log.warn(f"Vault refused an unseal key: {V.errors_of(state) or f'HTTP {status}'}")
            continue
        if not state.get("sealed", True):
            return


def _acquire_keys(ctx):
    persisted = _load_persisted(ctx)
    if persisted:
        return persisted["unseal_keys_b64"]
    threshold = int(ctx.flags.unseal_threshold)
    if not ctx.interactive:
        raise AbortByUser("Vault is sealed and no unseal keys are available.",
                          remediation="Run interactively to paste keys, or use --convenience.")
    ctx.log.info(f"Vault is sealed. Paste any {threshold} unseal keys:")
    out = []
    for i in range(threshold):
        out.append(ctx.prompt.ask(f"Unseal key {i + 1}", key="unseal-key"))
    return out


def _acquire_root_token(ctx):
    persisted = _load_persisted(ctx)
    if persisted and persisted.get("root_token"):
        return persisted["root_token"]
    if not ctx.interactive:
        raise AbortByUser("A Vault root token is required to configure PKI but none is available.",
                          remediation="Run interactively to paste it, or use --convenience mode.")
    return ctx.prompt.ask("Paste the Vault root token", key="vault-root-token")


def _load_persisted(ctx):
    if not os.path.exists(ctx.vault_keys_path):
        return None
    try:
        return json.load(open(ctx.vault_keys_path, encoding="utf-8"))
    except (ValueError, OSError):
        return None


# -- PKI ---------------------------------------------------------------------
def _setup_pki(ctx, root):
    # A Quick Start install has no installer state to restore these from: the flags' defaults
    # are the guide's values.
    ca = f"{ctx.cfg.get('ca_ttl_hours') or getattr(ctx.flags, 'ca_ttl_hours', 87600)}h"
    role_ttl = f"{ctx.cfg.get('role_max_ttl_hours') or getattr(ctx.flags, 'role_max_ttl_hours', 8760)}h"

    # kv-v2 at secret/ and pki at pki_int/ (idempotent: tolerate "already in use").
    V.require(ctx, "POST", "sys/mounts/secret", token=root, body={"type": "kv", "options": {"version": "2"}},
              what="the secret/ mount", tolerate="already in use")
    V.require(ctx, "POST", "sys/mounts/pki_int", token=root, body={"type": "pki"},
              what="the pki_int/ mount", tolerate="already in use")
    V.require(ctx, "POST", "sys/mounts/pki_int/tune", token=root, body={"max_lease_ttl": ca},
              what="the pki_int/ lease ceiling")

    # Root CA: only generate if absent.
    status, payload = V.call(ctx, "GET", "pki_int/cert/ca", token=root)
    if status == 200 and (payload.get("data") or {}).get("certificate"):
        ctx.log.detail("PKI root CA already present; keeping it.")
    else:
        V.require(ctx, "POST", "pki_int/root/generate/internal", token=root,
                  body={"common_name": _CA_CN, "ttl": ca}, what="the PKI root CA")
        ctx.log.detail(f"Generated PKI root CA ({_CA_CN}, ttl {ca}).")

    # Role 'lxd': client certificates only (operators and cluster trust), max_ttl below the CA,
    # so the backend's token cannot mint a server certificate for any name.
    V.require(ctx, "POST", "pki_int/roles/lxd", token=root, what="the PKI role 'lxd'",
              body={"allow_any_name": True, "max_ttl": role_ttl, "server_flag": False, "client_flag": True})
    ctx.log.detail(f"PKI role 'lxd' client certificates only, max_ttl {role_ttl} (CA {ca}).")
    ctx.state.set_artifact("vault_pki", True)


# -- the backend's own token -------------------------------------------------
def _backend_token(ctx, root, current):
    """Write the policy, then keep `current` when it is already a token under it, else mint a
    periodic orphan token. Orphaned, so revoking the token that made it leaves it alone."""
    V.require(ctx, "PUT", f"sys/policies/acl/{POLICY_NAME}", token=root,
              body={"policy": templates.vault_policy()}, what="the backend's policy")
    data = V.lookup_self(ctx, current) if current else None
    if data and POLICY_NAME in (data.get("policies") or []) and "root" not in data["policies"]:
        return current
    created = V.require(ctx, "POST", "auth/token/create-orphan", token=root, what="the backend's token",
                        body={"policies": [POLICY_NAME], "period": TOKEN_PERIOD,
                              "display_name": "orcastra-mini-backend"})
    token = (created.get("auth") or {}).get("client_token")
    if not token:
        raise VaultError("Vault created the backend's token but did not return it.",
                         remediation="Re-run the installer; the next attempt creates a new one.")
    ctx.log.add_secret(token)
    return token


def _write_env_token(ctx, token):
    # No .env.bak: a copy would keep the token being replaced, which is the point of replacing it.
    # An upgrade has its own backup for --rollback.
    with open(ctx.env_path, encoding="utf-8") as fh:
        text = fh.read()
    atomic_write(ctx, ctx.env_path, templates.set_env_value(text, "VAULT_TOKEN", token), mode=0o600,
                 backup=False)


def copies_holding(ctx, token):
    """Earlier .env backups in the install directory that still contain `token`."""
    import glob
    found = []
    for path in sorted(glob.glob(ctx.env_path + ".bak.*")):
        try:
            with open(path, encoding="utf-8") as fh:
                if token in fh.read():
                    found.append(path)
        except OSError:
            continue
    return found


def replace_root_token(ctx) -> bool:
    """Swap a root token an earlier install wrote into .env for the backend's own token, and
    narrow the PKI role to client certificates. Needs Vault unsealed; the caller restarts the
    backend. False when .env holds no root token."""
    current = _env_token(ctx)
    if not current or not V.wait_active(ctx, timeout=30) or not V.is_root(ctx, current):
        return False
    ctx.log.add_secret(current)
    # PATCH changes only the named fields and keeps the role's max_ttl and names as installed.
    V.require(ctx, "PATCH", "pki_int/roles/lxd", token=current, what="the PKI role 'lxd'",
              body={"server_flag": False, "client_flag": True})
    _write_env_token(ctx, _backend_token(ctx, current, None))
    stale = copies_holding(ctx, current)
    if stale:
        ctx.log.warn("These earlier copies of .env still hold the root token; delete them once you no "
                     "longer need them: " + ", ".join(os.path.basename(p) for p in stale))
    return True


# -- backend health ----------------------------------------------------------
def _env_token(ctx):
    if not os.path.exists(ctx.env_path):
        return ""
    return templates.get_env_value(open(ctx.env_path, encoding="utf-8").read(), "VAULT_TOKEN") or ""


def _backend_healthy(ctx):
    state, health = service_state(compose_ps(ctx), "backend")
    return state == "running" and health == "healthy"


def _wait_backend(ctx):
    ctx.log.info("Waiting for the backend to become healthy (start grace up to 120s) ...")
    if not wait_for(ctx, lambda: _backend_healthy(ctx), timeout=200, interval=5):
        ctx.log.warn("Backend not healthy yet; recent logs:")
        ctx.log.detail(tail_logs(ctx, "backend", 40))
        raise VaultError("backend did not become healthy after Vault setup.",
                         remediation="Check VAULT_TOKEN in .env and: docker compose logs backend")


def _install_auto_unseal_unit(ctx):
    ctx.log.warn("Auto-unseal unit requested - the host will unseal Vault on boot using the "
                 "persisted keys (removes the manual-unseal protection).")
    # The unit feeds the persisted keys via the compose vault exec on boot.
    script = ctx.bootstrap_helper_path  # reuse install dir; write a dedicated helper
    unseal_sh = os.path.join(ctx.install_dir, "vault-unseal.sh")
    body = _UNSEAL_SCRIPT.format(keys=ctx.vault_keys_path, port=V.port(ctx))
    atomic_write(ctx, unseal_sh, body, mode=0o750, backup=False)
    unit = _UNSEAL_UNIT.format(script=unseal_sh)
    sudo = [] if ctx.cfg.get("is_root") else ["sudo"]
    if ctx.proc.run(sudo + ["tee", "/etc/systemd/system/orcastra-vault-unseal.service"],
                    input=unit, mutating=True).ok:
        ctx.proc.run(sudo + ["systemctl", "daemon-reload"], mutating=True)
        ctx.proc.run(sudo + ["systemctl", "enable", "orcastra-vault-unseal.service"], mutating=True)
        ctx.log.ok("Installed orcastra-vault-unseal.service (auto-unseal on boot).")


# The keys go to Vault's loopback port in request bodies: a command-line argument would show
# them to every local user for as long as the process runs.
_UNSEAL_SCRIPT = """#!/usr/bin/env bash
set -euo pipefail
exec python3 - "{keys}" "{port}" <<'PY'
import json, sys, time, urllib.error, urllib.request
keys = json.load(open(sys.argv[1]))["unseal_keys_b64"]
base = "http://127.0.0.1:%s/v1/sys/" % sys.argv[2]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({{}}))

for attempt in range(60):  # Vault starts with Docker; give it two minutes to listen
    try:
        opener.open(base + "seal-status", timeout=5).close()
        break
    except urllib.error.HTTPError:
        break
    except (urllib.error.URLError, OSError):
        time.sleep(2)
else:
    sys.exit("vault did not answer on 127.0.0.1:%s" % sys.argv[2])
state = {{"sealed": True}}
for key in keys:
    req = urllib.request.Request(base + "unseal", data=json.dumps({{"key": key}}).encode(), method="PUT",
                                 headers={{"Content-Type": "application/json"}})
    try:
        with opener.open(req, timeout=10) as resp:
            state = json.load(resp)
    except urllib.error.HTTPError as exc:
        print("vault refused an unseal key: HTTP %d" % exc.code, file=sys.stderr)
        continue
    if not state.get("sealed", True):
        break
sys.exit(0 if not state.get("sealed", True) else "vault is still sealed")
PY
"""

_UNSEAL_UNIT = """[Unit]
Description=Orcastra Mini - unseal Vault on boot
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart={script}
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
"""
