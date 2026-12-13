"""The Mini installer's Vault calls: keys and tokens over loopback HTTP, the backend's own scoped
token, the root-token swap an upgrade makes, the boot-time unseal script, and the bootstrap's
pinned server key.

A small HTTP server stands in for Vault. It answers the paths the installer calls the way Vault
does and records each request, so the assertions read what reached Vault, not what was intended.
"""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

INSTALLER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, INSTALLER)

from orcastra_core.errors import VaultError                     # noqa: E402
from orcastra_mini_install import templates, vault_http          # noqa: E402
from orcastra_mini_install.phases import p10_vault, p11_bootstrap  # noqa: E402

ROOT = "hvs.root-token"
SCOPED = "hvs.scoped-token"


class FakeVault:
    """Answers like Vault for the installer's paths; `requests` keeps (method, path, token, body)."""

    def __init__(self, keys=("k1", "k2", "k3"), threshold=2):
        self.keys, self.threshold = list(keys), threshold
        self.given = set()
        self.tokens = {ROOT: ["root"]}
        self.mounts = set()
        self.has_ca = False
        self.role = None
        self.policies = {}
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _answer(self, status, payload=None):
                raw = json.dumps(payload or {}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                token = self.headers.get("X-Vault-Token")
                path = self.path[len("/v1/"):]
                fake.requests.append((self.command, path, token, body, self.headers.get("Content-Type")))
                self._answer(*fake.answer(self.command, path, token, body))

            do_GET = do_PUT = do_POST = do_PATCH = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def sealed(self):
        return len(self.given) < self.threshold

    def answer(self, method, path, token, body):
        if path == "sys/seal-status":
            return 200, {"sealed": self.sealed(), "t": self.threshold}
        if path == "sys/health":
            return (503 if self.sealed() else 200), {"sealed": self.sealed()}
        if path == "sys/unseal":
            if body["key"] not in self.keys:
                return 400, {"errors": ["Unseal failed, invalid key"]}
            self.given.add(body["key"])
            return 200, {"sealed": self.sealed(), "t": self.threshold}
        if self.sealed():
            return 503, {"errors": ["Vault is sealed"]}
        policies = self.tokens.get(token)
        if path == "auth/token/lookup-self":
            return (200, {"data": {"policies": policies}}) if policies else (403, {"errors": ["permission denied"]})
        if policies != ["root"]:
            return 403, {"errors": ["permission denied"]}
        if path.startswith("sys/mounts/") and not path.endswith("/tune"):
            mount = path[len("sys/mounts/"):]
            if mount in self.mounts:
                return 400, {"errors": [f"path is already in use at {mount}/"]}
            self.mounts.add(mount)
            return 204, None
        if path.endswith("/tune"):
            return 204, None
        if path == "pki_int/cert/ca":
            return 200, {"data": {"certificate": "-----BEGIN CERTIFICATE-----" if self.has_ca else ""}}
        if path == "pki_int/root/generate/internal":
            self.has_ca = True
            return 200, {"data": {"certificate": "x"}}
        if path == "pki_int/roles/lxd":
            if method == "PATCH":
                if self.role is None:
                    return 404, {"errors": ["role not found"]}
                self.role.update(body)
            else:
                self.role = dict(body)
            return 200, {"data": self.role}
        if path.startswith("sys/policies/acl/"):
            self.policies[path.rsplit("/", 1)[1]] = body["policy"]
            return 204, None
        if path == "auth/token/create-orphan":
            self.tokens[SCOPED] = ["default"] + body["policies"]
            return 200, {"auth": {"client_token": SCOPED, "policies": body["policies"]}}
        return 404, {"errors": [f"no handler for {path}"]}


class Log:
    def __init__(self):
        self.lines, self.secrets = [], []

    def add_secret(self, value):
        self.secrets.append(value)

    def __getattr__(self, name):
        return lambda *a, **k: self.lines.append((name, a[0] if a else ""))


def make_ctx(vault, env_token=""):
    root = tempfile.mkdtemp(prefix="mini-vault-")
    env = os.path.join(root, ".env")
    with open(env, "w") as fh:
        fh.write(f"CONTAINER_PREFIX=orcastra-mini\nVAULT_TOKEN={env_token}\n")
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(ok=True, rc=0, out="", combined="")

    ctx = SimpleNamespace(
        flags=SimpleNamespace(vault_host_port=vault.port, convenience=False, auto_unseal_unit=False),
        env_path=env, install_dir=root, log=Log(), dry_run=False,
        cfg={"ca_ttl_hours": 87600, "role_max_ttl_hours": 8760},
        state=SimpleNamespace(set_artifact=lambda *a: None),
        proc=SimpleNamespace(run=run), compose_argv=lambda *a: ["docker", "compose", *a])
    ctx.calls = calls
    return ctx, root


def read(path):
    with open(path) as fh:
        return fh.read()


def env_token(ctx):
    return templates.get_env_value(read(ctx.env_path), "VAULT_TOKEN")


class VaultCallsTravelOverHttp(unittest.TestCase):
    def setUp(self):
        self.vault = FakeVault()
        self.ctx, self.dir = make_ctx(self.vault)

    def tearDown(self):
        self.vault.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_unseal_keys_go_in_request_bodies_and_a_refused_key_is_skipped(self):
        p10_vault._unseal(self.ctx, ["wrong", "k1", "k2", "k3"])
        self.assertFalse(self.vault.sealed())
        sent = [body["key"] for (method, path, _, body, _) in self.vault.requests if path == "sys/unseal"]
        self.assertEqual(sent, ["wrong", "k1", "k2"], "stops once Vault opens")
        self.assertTrue(any("refused an unseal key" in str(line) for line in self.ctx.log.lines))
        self.assertEqual(self.ctx.calls, [], "no command line carried a key")
        self.assertIn("k1", self.ctx.log.secrets)

    def test_the_port_comes_from_env_when_no_flag_names_it(self):
        self.ctx.flags.vault_host_port = None
        with open(self.ctx.env_path, "a") as fh:
            fh.write("VAULT_HOST_PORT=18200\n")
        self.assertEqual(vault_http.port(self.ctx), 18200)
        os.remove(self.ctx.env_path)
        self.assertEqual(vault_http.port(self.ctx), 8200)

    def test_an_unreachable_vault_is_status_zero_not_an_exception(self):
        self.vault.close()
        self.assertEqual(vault_http.call(self.ctx, "GET", "sys/seal-status"), (0, {}))
        self.vault = FakeVault()  # tearDown closes it


class TheBackendGetsItsOwnToken(unittest.TestCase):
    def setUp(self):
        self.vault = FakeVault()
        self.vault.given = {"k1", "k2"}
        self.ctx, self.dir = make_ctx(self.vault)

    def tearDown(self):
        self.vault.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_fresh_setup_makes_client_only_pki_and_a_scoped_periodic_orphan(self):
        p10_vault._setup_pki(self.ctx, ROOT)
        self.assertEqual(self.vault.mounts, {"secret", "pki_int"})
        self.assertTrue(self.vault.has_ca)
        self.assertEqual(self.vault.role, {"allow_any_name": True, "max_ttl": "8760h",
                                           "server_flag": False, "client_flag": True})
        token = p10_vault._backend_token(self.ctx, ROOT, None)
        self.assertEqual(token, SCOPED)
        self.assertEqual(self.vault.policies["orcastra-mini"], templates.vault_policy())
        create = [r for r in self.vault.requests if r[1] == "auth/token/create-orphan"][0]
        self.assertEqual(create[3], {"policies": ["orcastra-mini"], "period": "720h",
                                     "display_name": "orcastra-mini-backend"})
        self.assertEqual(self.ctx.calls, [], "no command line carried the root token")

    def test_a_second_run_keeps_mounts_ca_and_the_existing_scoped_token(self):
        p10_vault._setup_pki(self.ctx, ROOT)
        first = p10_vault._backend_token(self.ctx, ROOT, None)
        p10_vault._setup_pki(self.ctx, ROOT)
        generated = [r for r in self.vault.requests if r[1] == "pki_int/root/generate/internal"]
        self.assertEqual(len(generated), 1, "the CA is generated once")
        self.assertEqual(p10_vault._backend_token(self.ctx, ROOT, first), first)
        created = [r for r in self.vault.requests if r[1] == "auth/token/create-orphan"]
        self.assertEqual(len(created), 1, "a token already under the policy is kept")

    def test_the_policy_covers_every_path_family_the_backend_writes(self):
        policy = templates.vault_policy()
        for path in ('"secret/data/clusters/*"', '"pki_int/issue/lxd"', '"secret/data/integrations/*"',
                     '"secret/data/my_keys/*"', '"secret/data/extensions/*"', '"secret/data/orcastra/*"',
                     '"auth/token/renew-self"', '"auth/token/lookup-self"'):
            self.assertIn(path, policy)
        self.assertNotIn("sudo", policy)
        self.assertNotIn('"sys/', policy)

    def test_a_refusal_names_what_vault_refused(self):
        with self.assertRaises(VaultError) as caught:
            p10_vault._backend_token(self.ctx, "hvs.not-a-token", None)
        self.assertIn("policy", str(caught.exception))
        self.assertIn("permission denied", caught.exception.remediation)


class AnUpgradeSwapsTheRootTokenOut(unittest.TestCase):
    def setUp(self):
        self.vault = FakeVault()
        self.vault.given = {"k1", "k2"}
        self.vault.role = {"allow_any_name": True, "max_ttl": "4380h"}

    def tearDown(self):
        self.vault.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_root_in_env_becomes_the_scoped_token_and_the_role_keeps_its_lifetime(self):
        ctx, self.dir = make_ctx(self.vault, env_token=ROOT)
        self.assertTrue(p10_vault.replace_root_token(ctx))
        self.assertEqual(env_token(ctx), SCOPED)
        self.assertNotIn(ROOT, read(ctx.env_path))
        self.assertEqual(oct(os.stat(ctx.env_path).st_mode & 0o777), "0o600")
        self.assertEqual(self.vault.role, {"allow_any_name": True, "max_ttl": "4380h",
                                           "server_flag": False, "client_flag": True})
        patch = [r for r in self.vault.requests if r[0] == "PATCH"][0]
        self.assertEqual(patch[4], "application/merge-patch+json")

    def test_the_swap_leaves_no_new_copy_of_the_root_token_and_names_old_ones(self):
        ctx, self.dir = make_ctx(self.vault, env_token=ROOT)
        old = ctx.env_path + ".bak.1700000000"
        with open(old, "w") as fh:
            fh.write(f"VAULT_TOKEN={ROOT}\n")
        self.assertTrue(p10_vault.replace_root_token(ctx))
        holding = [p for p in os.listdir(self.dir) if ROOT in read(os.path.join(self.dir, p))]
        self.assertEqual(holding, [os.path.basename(old)], "only the copy that predates the swap")
        self.assertTrue(any("earlier copies of .env" in str(line) and "bak.1700000000" in str(line)
                            for line in ctx.log.lines))

    def test_a_scoped_token_is_left_alone(self):
        self.vault.tokens[SCOPED] = ["default", "orcastra-mini"]
        ctx, self.dir = make_ctx(self.vault, env_token=SCOPED)
        self.assertFalse(p10_vault.replace_root_token(ctx))
        self.assertEqual(env_token(ctx), SCOPED)
        self.assertEqual([r for r in self.vault.requests if r[0] != "GET"], [])

    def test_a_sealed_vault_changes_nothing(self):
        self.vault.given = set()
        ctx, self.dir = make_ctx(self.vault, env_token=ROOT)
        self.assertFalse(vault_http.wait_active(ctx, timeout=0.3, interval=0.1))
        from unittest import mock
        with mock.patch.object(vault_http, "wait_active", return_value=False):
            self.assertFalse(p10_vault.replace_root_token(ctx))
        self.assertEqual(env_token(ctx), ROOT)
        self.vault.given = {"k1", "k2"}
        self.assertTrue(vault_http.wait_active(ctx, timeout=0.3, interval=0.1))


class TheBootUnsealScript(unittest.TestCase):
    def setUp(self):
        self.vault = FakeVault()
        self.dir = tempfile.mkdtemp(prefix="mini-unseal-")
        self.keys = os.path.join(self.dir, "vault-init.json")
        with open(self.keys, "w") as fh:
            json.dump({"unseal_keys_b64": ["wrong", "k1", "k2", "k3"]}, fh)
        self.script = os.path.join(self.dir, "vault-unseal.sh")
        with open(self.script, "w") as fh:
            fh.write(p10_vault._UNSEAL_SCRIPT.format(keys=self.keys, port=self.vault.port))

    def tearDown(self):
        self.vault.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_it_opens_vault_with_keys_in_bodies_and_exits_zero(self):
        done = subprocess.run(["bash", self.script], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self.vault.sealed())
        self.assertIn("refused an unseal key: HTTP 400", done.stderr)
        self.assertNotIn("k1", read(self.script), "the keys stay in the keys file")

    def test_it_fails_loudly_when_the_keys_cannot_open_vault(self):
        with open(self.keys, "w") as fh:
            json.dump({"unseal_keys_b64": ["k1"]}, fh)
        done = subprocess.run(["bash", self.script], capture_output=True, text=True, timeout=60)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("still sealed", done.stderr)


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed to make a certificate")
class TheBootstrapPinsTheServerKey(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mini-pin-")
        self.crt = os.path.join(self.dir, "server.crt")
        key = os.path.join(self.dir, "server.key")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-keyout", key, "-out", self.crt, "-subj", "/CN=pin.test"],
                       check=True, capture_output=True)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_the_pin_is_the_sha256_of_the_certificate_public_key(self):
        def run(argv, **kw):
            done = subprocess.run(argv, capture_output=True, text=True)
            return SimpleNamespace(ok=done.returncode == 0, out=done.stdout, combined=done.stdout + done.stderr)

        ctx = SimpleNamespace(server_crt=self.crt, proc=SimpleNamespace(run=run))
        pem = subprocess.run(["openssl", "x509", "-pubkey", "-noout", "-in", self.crt],
                             capture_output=True, text=True, check=True).stdout
        der = subprocess.run(["openssl", "pkey", "-pubin", "-outform", "der"], input=pem.encode(),
                             capture_output=True, check=True).stdout
        expected = "sha256//" + base64.b64encode(hashlib.sha256(der).digest()).decode()
        self.assertEqual(p11_bootstrap.server_key_pin(ctx), expected)

    def test_the_helper_pins_the_key_and_keeps_the_token_off_curl_arguments(self):
        helper = p11_bootstrap._CLIENT_HELPER.format(base="https://192.0.2.10:6969", token="tok",
                                                     cn="admin", pin="sha256//abc=")
        self.assertIn('PIN="sha256//abc="', helper)
        self.assertIn('--pinnedpubkey "$PIN"', helper)
        self.assertIn("--data-binary @-", helper)
        curl_lines = [line for line in helper.splitlines() if "curl " in line]
        self.assertTrue(curl_lines)
        for line in curl_lines:
            self.assertNotIn("$TOKEN\" |", line.split("|", 1)[-1])
        self.assertNotIn(" -d ", helper)
        subprocess.run(["bash", "-n"], input=helper, text=True, check=True)


class AnUpgradeTurnsMlockOff(unittest.TestCase):
    """Vault 2.x cannot be granted mlock in the image, and raft storage should run without it."""

    OLD = 'storage "raft" {\n  path = "/vault/data"\n}\n# keep me\napi_addr = "http://vault:8200"\ndisable_mlock = false\n'

    def test_the_shipped_setting_is_flipped_and_the_rest_kept(self):
        new = templates.upgrade_vault_hcl(self.OLD)
        self.assertIn("disable_mlock = true", new)
        self.assertNotIn("disable_mlock = false", new)
        self.assertIn("# keep me", new)
        self.assertEqual(templates.upgrade_vault_hcl(new), new, "a second upgrade changes nothing")

    def test_a_file_without_the_setting_gains_it(self):
        self.assertTrue(templates.upgrade_vault_hcl('ui = true\n').endswith("disable_mlock = true\n"))

    def test_the_new_install_block_already_has_it(self):
        self.assertEqual(templates.upgrade_vault_hcl(templates.vault_hcl()), templates.vault_hcl())

    def test_the_compose_vault_service_skips_setcap_and_asks_for_no_ipc_lock(self):
        compose = templates.render_compose()
        vault = compose.split("\n  vault:\n", 1)[1].split("\n  backend:\n", 1)[0]
        self.assertIn("SKIP_SETCAP=true", vault)
        self.assertNotIn("IPC_LOCK", vault)

    def test_preflight_reads_active_swap(self):
        from orcastra_mini_install.phases import p01_preflight
        with tempfile.NamedTemporaryFile("w", suffix="swaps", delete=False) as fh:
            fh.write("Filename\tType\tSize\tUsed\tPriority\n/swap.img  file  4194300  0  -2\n")
        try:
            self.assertEqual(p01_preflight.swap_devices(fh.name), ["/swap.img"])
        finally:
            os.remove(fh.name)
        self.assertEqual(p01_preflight.swap_devices("/nonexistent/swaps"), [])


class InitOutputStaysOutOfTheLog(unittest.TestCase):
    """Guided mode promises the keys and root token are never written to disk; install.log is disk."""

    def test_vault_init_runs_with_its_output_unlogged(self):
        import io
        from contextlib import redirect_stdout
        answer = json.dumps({"unseal_keys_b64": ["k1", "k2", "k3"], "root_token": ROOT})
        seen = {}

        def run(argv, **kw):
            seen.update(kw)
            return SimpleNamespace(ok=True, rc=0, out=answer, combined=answer)

        ctx = SimpleNamespace(
            flags=SimpleNamespace(unseal_shares=3, unseal_threshold=2, convenience=False),
            interactive=False, log=Log(), state=SimpleNamespace(set_artifact=lambda *a: None),
            proc=SimpleNamespace(run=run), vault_exec_argv=lambda args: ["vault", *args])
        with redirect_stdout(io.StringIO()):
            keys, root = p10_vault._init(ctx)
        self.assertEqual((keys, root), (["k1", "k2", "k3"], ROOT))
        self.assertIs(seen.get("quiet_output"), True)
        self.assertTrue({"k1", "k2", "k3", ROOT} <= set(ctx.log.secrets))


if __name__ == "__main__":
    unittest.main()
