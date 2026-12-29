"""Unit tests for the Full installer: answers and validation, rendering of every file it
deploys, firewall rules, secrets formats, and the guarantees around secrets and state.

Run:  cd installer && python3 -m unittest discover -s tests -v
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

INSTALLER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, INSTALLER)
sys.path.insert(0, os.path.join(INSTALLER, "tools"))

import check_full_assets  # noqa: E402
from orcastra_core.errors import ConfigError, DockerError, InstallError  # noqa: E402
from orcastra_full_install import (authentik_api, cloudinit, cmp_render, compose, config as C,  # noqa: E402
                                   _blocks, bundled, firewall, os_render, pki, secrets,
                                   topology as T, wizard_lib as W)
from orcastra_full_install.cli import build_parser  # noqa: E402
from orcastra_full_install.remote import Remote  # noqa: E402

IPS = {"vault": "10.77.0.11", "authentik": "10.77.0.12", "opensearch": "10.77.0.13", "cmp": "10.77.0.14"}


class Merge(unittest.TestCase):
    def test_precedence_cli_answers_default(self):
        v = C.merge({"SIZING": "production", "IP_VAULT": None}, {"SIZING": "custom", "IP_VAULT": "10.0.0.5"})
        self.assertEqual(v["SIZING"], "production")
        self.assertEqual(v["IP_VAULT"], "10.0.0.5")
        self.assertEqual(v["PORT_CMP"], "4321")
        self.assertNotIn("IP_CMP", v)  # left for the wizard

    def test_unknown_answer_key_refused(self):
        with self.assertRaises(ConfigError):
            C.merge({}, {"IP_VALT": "1"})

    def test_frozen_changes(self):
        prev = {"IP_VAULT": "10.0.0.5", "HOST_ADDRESS": "1.1.1.1"}
        self.assertEqual(C.frozen_changes(prev, {"IP_VAULT": "10.0.0.6", "HOST_ADDRESS": "2.2.2.2"}),
                         ["IP_VAULT"])

    def test_admin_password_not_a_cli_flag(self):
        opts = [a for act in build_parser()._actions for a in act.option_strings]
        self.assertNotIn("--admin-password", opts)
        self.assertIn("--ip-vault", opts)


class Validators(unittest.TestCase):
    def test_subnet(self):
        self.assertIsNone(C.v_subnet("10.77.0.1/24"))
        self.assertIsNotNone(C.v_subnet("8.8.8.1/24"))     # public
        self.assertIsNotNone(C.v_subnet("10.77.0.0/24"))   # network address as gateway
        self.assertIsNotNone(C.v_subnet("10.77.0.1/30"))   # too small
        self.assertIsNotNone(C.v_subnet("nonsense"))

    def test_ip_in_subnet(self):
        chk = C.v_ip_in("10.77.0.1/24", "10.77.0.1")
        self.assertIsNone(chk("10.77.0.11"))
        self.assertIn("gateway", chk("10.77.0.1"))
        self.assertIn("outside", chk("10.78.0.11"))
        self.assertIn("broadcast", chk("10.77.0.255"))
        self.assertIsNotNone(chk("fe80::1"))

    def test_misc(self):
        self.assertIsNone(C.v_port("9000"))
        self.assertIsNotNone(C.v_port("70000"))
        self.assertIsNotNone(C.v_port("abc"))
        self.assertIsNone(C.v_email("a@b.co"))
        self.assertIsNotNone(C.v_email("nope"))
        self.assertIsNotNone(C.v_password("short"))
        self.assertIsNone(C.v_password("long-enough-pass"))
        self.assertIsNone(C.v_version(T.CMP_VERSION_DEFAULT))
        self.assertIsNotNone(C.v_version("9.9.9"))
        self.assertIsNotNone(C.v_name("Bad_Name"))

    def test_unique(self):
        with self.assertRaises(ConfigError):
            C.check_unique({"IP_A": "1", "IP_B": "1"}, ["IP_A", "IP_B"], "IP")

    def test_sizes_override(self):
        s = C.sizes_from({"SIZING": "compact", "MEM_OPENSEARCH": "8"})
        self.assertEqual(s["opensearch"]["mem"], 8)
        self.assertEqual(s["vault"], T.SIZING["compact"]["vault"])
        with self.assertRaises(ConfigError):
            C.sizes_from({"SIZING": "compact", "CPU_CMP": "zero"})


class Topology(unittest.TestCase):
    def test_heap(self):
        self.assertEqual(T.opensearch_heap_gib(16), 8)
        self.assertEqual(T.opensearch_heap_gib(6), 3)
        self.assertEqual(T.opensearch_heap_gib(1), 1)
        self.assertEqual(T.opensearch_heap_gib(128), 31)

    def test_backend_limits_fit_the_instance(self):
        for cpu, mem in ((2, 3), (2, 4), (4, 8), (8, 32)):
            lim = T.backend_limits(cpu, mem)
            self.assertLessEqual(int(lim["BACKEND_CPUS"]), cpu)
            self.assertLess(int(lim["BACKEND_MEM_LIMIT"].rstrip("g")), mem)


class Firewall(unittest.TestCase):
    def test_vm_interface_and_allow_lists(self):
        text = firewall.render("vault", IPS, "10.77.0.1")
        # fail closed: only internal interfaces are trusted, never "everything but the NIC"
        self.assertNotIn("iifname !=", text)
        self.assertIn('iifname { "lo", "docker0" } accept', text)
        self.assertIn('iifname "br-*" accept', text)
        self.assertIn("tcp dport 22 ip saddr { 10.77.0.1 } accept", text)
        self.assertIn("tcp dport 8200 ip saddr { 10.77.0.1, 10.77.0.14 } accept", text)
        self.assertNotIn("orcastra_nat", text)
        self.assertTrue(text.splitlines()[1].startswith("table inet orcastra_fw"))
        self.assertIn("delete table inet orcastra_fw", text)
        self.assertNotIn("flush ruleset", text)

    def test_docker_ports_matched_by_original_destination(self):
        text = firewall.render("opensearch", IPS, "10.77.0.1")
        self.assertIn("ct status dnat ct original proto-dst 9200 ip saddr { 10.77.0.1, 10.77.0.11, 10.77.0.14 }", text)
        self.assertIn("ct original proto-dst 5601 accept", text)

    def test_hairpin_only_for_authentik_on_cmp(self):
        text = firewall.render("cmp", IPS, "10.77.0.1",
                               {"listen": "192.0.2.10", "port": 9000, "target": IPS["authentik"]})
        self.assertIn("ip daddr 192.0.2.10 tcp dport 9000 dnat to 10.77.0.12:9000", text)
        self.assertEqual(text.count("dnat to"), 2)  # prerouting + output

    def test_nft_syntax_if_available(self):
        nft = "/usr/sbin/nft"
        if not os.path.exists(nft) or os.geteuid() != 0:
            self.skipTest("nft not available")
        text = firewall.render("cmp", IPS, "10.77.0.1",
                               {"listen": "192.0.2.10", "port": 9000, "target": IPS["authentik"]})
        with tempfile.NamedTemporaryFile("w", suffix=".nft", delete=False) as fh:
            fh.write(text)
        try:
            cp = subprocess.run([nft, "-c", "-f", fh.name], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stderr)
        finally:
            os.unlink(fh.name)


class Rendering(unittest.TestCase):
    def test_asset_parity_tool(self):
        self.assertEqual(check_full_assets.main(), 0)

    def test_cmp_env(self):
        env = cmp_render.env(check_full_assets._Ctx())
        lines = [l for l in env.splitlines() if l and not l.startswith("#")]
        self.assertFalse([l for l in lines if "<" in l])
        kv = dict(l.split("=", 1) for l in lines)
        # Postgres and Redis stay on the compose file's loopback default; an explicit address
        # here is how a template value once published them on every interface.
        for key in ("POSTGRES_PORT", "REDIS_PORT", "POSTGRES_BIND", "REDIS_BIND"):
            self.assertNotIn(key, kv)
        self.assertTrue(kv["AUTHENTIK_ISSUER"].endswith("/application/o/orcastra-dashboard/"))
        self.assertEqual(kv["AUTHENTIK_API_URL"], "http://10.77.0.12:9000")
        self.assertNotIn("10.0.0.0/8", kv["TRUSTED_PROXY_CIDRS"])

    def test_opensearch_without_demo_certs(self):
        y = os_render.opensearch_yml()
        self.assertNotIn("allow_unsafe_democertificates: true", y)
        self.assertNotIn("kirk", y)
        self.assertIn("nodes_dn", y)
        c = os_render.compose(3)
        self.assertIn("-Xms3g -Xmx3g", c)
        self.assertIn("DISABLE_INSTALL_DEMO_CONFIG=true", c)
        self.assertNotIn('"9300:9300"', c)
        d = os_render.dashboards_yml()
        self.assertIn("verificationMode: full", d)
        self.assertIn("cookie.secure: false", d)
        self.assertNotIn("cookie.secure: true", d)
        self.assertNotIn("opensearch.password", d.replace("# opensearch.password", ""))
        env = os_render.env(check_full_assets._Secrets(), "10.77.0.13", "192.0.2.10")
        self.assertIn("VM3_PRIVATE_IP=10.77.0.13\n", env)
        self.assertIn("FLUENTBIT_PASSWORD=", env)

    def test_guide_objects_in_order(self):
        paths = [p for p, _ in _blocks.OS_API]
        self.assertEqual(len(paths), 13)
        self.assertEqual(_blocks.OS_API[-1][1]["persistent"],
                         {"plugins.index_state_management.history.number_of_replicas": 0})
        self.assertLess(paths.index("_index_template/security-auditlog-template"),
                        paths.index("_plugins/_ism/policies/security-auditlog-policy"))
        self.assertLess(paths.index("_snapshot/orcastra-archive"),
                        paths.index("_plugins/_ism/policies/orcastra-access-policy"))
        self.assertFalse([p for p in paths if p.startswith("_plugins/_security")])

    def test_pki_matches_the_guide_dns(self):
        if not shutil.which("openssl"):
            self.skipTest("openssl missing")
        with tempfile.TemporaryDirectory() as d:
            p = pki.ensure(d, "10.77.0.13", ["192.0.2.10"])
            def subject(cert):
                return subprocess.run(["openssl", "x509", "-noout", "-subject", "-nameopt", "RFC2253",
                                       "-in", cert], stdout=subprocess.PIPE,
                                      universal_newlines=True).stdout.strip().split("=", 1)[1]
            y = os_render.opensearch_yml()
            self.assertIn(f'"{subject(p["node"])}"', y)
            self.assertIn(f'"{subject(p["admin"])}"', y)
            san = subprocess.run(["openssl", "x509", "-noout", "-ext", "subjectAltName", "-in", p["node"]],
                                 stdout=subprocess.PIPE, universal_newlines=True).stdout
            for want in ("DNS:opensearch", "IP Address:10.77.0.13", "IP Address:192.0.2.10"):
                self.assertIn(want, san)
            self.assertEqual(os.stat(p["ca_key"]).st_mode & 0o777, 0o600)
            mtime = os.stat(p["node"]).st_mtime
            pki.ensure(d, "10.77.0.13", ["192.0.2.10"])
            self.assertEqual(os.stat(p["node"]).st_mtime, mtime)

    def test_watchdog_replica_heal_is_best_effort(self):
        from orcastra_full_install import maintain, opensearch_api
        from orcastra_full_install.httpapi import HttpError
        logged = []
        ctx = type("C", (), {"log": type("L", (), {"ok": lambda s, m: logged.append(m),
                                                   "warn": lambda s, m: logged.append("W " + m)})()})()
        calls = []
        orig = (opensearch_api.health, opensearch_api.zero_replicas)
        try:
            opensearch_api.health = lambda c: {"status": "green", "unassigned_shards": 0}
            opensearch_api.zero_replicas = lambda c: calls.append(1) or []
            maintain._zero_replicas(ctx)
            self.assertEqual(calls, [])
            opensearch_api.health = lambda c: {"status": "yellow", "unassigned_shards": 1}
            opensearch_api.zero_replicas = lambda c: [".opendistro-ism-managed-index-history-x"]
            maintain._zero_replicas(ctx)
            self.assertIn("Set 0 replicas on .opendistro-ism-managed-index-history-x", logged)
            def down(c):
                raise HttpError(0, "refused", "https://x")
            opensearch_api.health = down
            maintain._zero_replicas(ctx)
            self.assertTrue(logged[-1].startswith("W OpenSearch replica check skipped"))
        finally:
            opensearch_api.health, opensearch_api.zero_replicas = orig

    def test_logging_ca_paths(self):
        from orcastra_full_install.phases import p12_vault_logging, p13_cmp
        c = p12_vault_logging.conf(check_full_assets._Ctx())
        self.assertIn("tls.verify        On", c)
        self.assertIn(p12_vault_logging.CA_PATH, c)
        self.assertNotIn("<", c)
        override = bundled.text("cmp/docker-compose.orcastra.yml")
        self.assertIn(f"./{p13_cmp.CA}:/fluent-bit/etc/orcastra-logging-ca.pem:ro", override)

    def test_cloud_init_carries_no_secret(self):
        ud = cloudinit.user_data("ssh-ed25519 AAAA test", vm=True)
        self.assertTrue(ud.startswith("#cloud-config\n"))
        doc = json.loads(ud.split("\n", 1)[1])
        self.assertEqual(doc["users"][0]["ssh_authorized_keys"], ["ssh-ed25519 AAAA test"])
        self.assertFalse(doc["ssh_pwauth"])
        self.assertIn("vm.max_map_count", ud)
        self.assertNotIn("vm.max_map_count", cloudinit.user_data("k", vm=False))

    def test_authentik_waits_for_blueprint_objects(self):
        from orcastra_core import retry
        answers = iter([None, None, {"pk": 7}])
        orig = (authentik_api._one, authentik_api.wait_until)
        try:
            authentik_api._one = lambda c, path, **q: next(answers)
            authentik_api.wait_until = lambda pred, timeout, interval: retry.wait_until(pred, timeout=5, interval=0.01)
            self.assertEqual(authentik_api._blueprint_object(None, "/flows/instances/", "flow x", slug="x"), {"pk": 7})
            authentik_api._one = lambda c, path, **q: None
            authentik_api.wait_until = lambda pred, timeout, interval: retry.wait_until(pred, timeout=0.05, interval=0.01)
            with self.assertRaises(InstallError):
                authentik_api._blueprint_object(None, "/flows/instances/", "flow x", slug="x")
        finally:
            authentik_api._one, authentik_api.wait_until = orig

    def test_authentik_shell_code_compiles(self):
        code = authentik_api._SHELL.format(set_password="True", password=json.dumps("p'w\"x"),
                                           email=json.dumps("a@b.co"), ident=json.dumps("t"),
                                           key=json.dumps("k"))
        compile(code, "<ak shell>", "exec")


class Secrets(unittest.TestCase):
    def test_formats(self):
        key = secrets.fernet_key()
        self.assertEqual(len(key), 44)
        self.assertEqual(len(base64.urlsafe_b64decode(key)), 32)
        self.assertRegex(secrets.GENERATORS["cmp_postgres_password"](), r"^[0-9a-f]{32}$")
        self.assertRegex(secrets.alnum(40), r"^[A-Za-z0-9]{40}$")

    def test_store_persists_before_use_and_is_private(self):
        class L:
            def __init__(self):
                self.s = set()

            def add_secret(self, v):
                self.s.add(v)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "dep", "secrets.json")
            lg = L()
            st = secrets.SecretStore(p, lg)
            st.ensure_all()
            st.put("vault_dashboard_token", "hvs.example")
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
            again = secrets.SecretStore(p, L()).load()
            self.assertEqual(again.get("vault_dashboard_token"), "hvs.example")
            self.assertEqual(again.get("oidc_client_id"), st.get("oidc_client_id"))
            self.assertIn("hvs.example", lg.s)


class RemoteGuard(unittest.TestCase):
    def test_secret_in_script_refused(self):
        class R:
            _secrets = {"supersecretvalue"}

        class Lg:
            redactor = R()

        class Lx:
            log = Lg()
            lxc = "lxc"
            project = "p"
        with self.assertRaises(InstallError):
            Remote(Lx(), "i").run("echo supersecretvalue")


class SecurityHardening(unittest.TestCase):
    def test_unseal_never_sends_more_than_the_threshold(self):
        from orcastra_full_install import vault_api
        keys = vault_api.unseal_keys({"keys_base64": ["a", "b", "c", "d", "e"], "keys_threshold": 3})
        self.assertEqual(keys, ["a", "b", "c"])

    def test_http_client_ignores_proxy_env_and_verifies_tls(self):
        import urllib.request
        from orcastra_full_install.httpapi import Client
        import http.server
        import threading

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        os.environ["http_proxy"] = "http://127.0.0.1:9"  # a dead proxy: using it would fail
        os.environ["no_proxy"] = ""
        try:
            body = Client(f"http://127.0.0.1:{srv.server_port}").get("/")
            self.assertEqual(body, {"ok": True})
        finally:
            del os.environ["http_proxy"]
            del os.environ["no_proxy"]
            srv.shutdown()
        tls = Client("https://10.0.0.1:9200")
        import ssl
        self.assertEqual(tls.ctx.verify_mode, ssl.CERT_REQUIRED)

    def test_static_validators(self):
        self.assertIsNone(C.v_image("ubuntu:24.04"))
        self.assertIsNotNone(C.v_image("--project=x"))
        self.assertIsNone(C.v_source("/dev/sdb"))
        self.assertIsNotNone(C.v_source("dev/sdb; rm -rf /"))

    def test_remote_write_uses_mktemp_and_no_symlink_chown(self):
        seen = {}

        class P:
            def run(self, argv, **kw):
                seen["script"] = argv[-1]
                from orcastra_core.proc import Result
                return Result(0, "", "", argv)

        class R:
            _secrets = set()

        class Lg:
            redactor = R()

        class Lx:
            log = Lg()
            lxc = "lxc"
            project = "p"
            proc = P()
        Remote(Lx(), "i").write("/etc/x.conf", "body", mode="0600", owner="1000:1000")
        self.assertIn("mktemp -p", seen["script"])
        self.assertIn("chown -h 1000:1000", seen["script"])


class HostFixRevert(unittest.TestCase):
    def test_revert_uses_the_right_ufw_syntax_and_removes_sysctl(self):
        from orcastra_full_install import hostfix

        calls = []

        class P:
            def run(self, argv, **kw):
                calls.append(argv)

        class St:
            def artifact(self, k):
                return {"bridge": "br9", "fixes": ["ufw", "sysctl"]}

        class Ctx:
            proc = P()
            state = St()
        with tempfile.TemporaryDirectory() as d:
            old = hostfix.SYSCTL_PATH
            hostfix.SYSCTL_PATH = os.path.join(d, "60-orcastra.conf")
            open(hostfix.SYSCTL_PATH, "w").close()
            try:
                hostfix.revert(Ctx())
                self.assertFalse(os.path.exists(hostfix.SYSCTL_PATH))
            finally:
                hostfix.SYSCTL_PATH = old
        self.assertIn(["ufw", "delete", "allow", "in", "on", "br9"], calls)
        self.assertIn(["ufw", "route", "delete", "allow", "in", "on", "br9"], calls)
        self.assertIn(["ufw", "route", "delete", "allow", "out", "on", "br9"], calls)


class WizardHelpers(unittest.TestCase):
    def test_ports_and_owners(self):
        self.assertEqual(W.expand_ports("80,443,8000-8002"), {80, 443, 8000, 8001, 8002})
        fwds = [{"network": "lxdbr0", "listen_address": "1.2.3.4", "config": {},
                 "ports": [{"protocol": "tcp", "listen_port": "9000", "target_address": "10.0.0.9"}]}]
        self.assertIn("10.0.0.9", W.forward_port_owner(fwds, "1.2.3.4", 9000))
        self.assertIsNone(W.forward_port_owner(fwds, "1.2.3.4", 9001))
        self.assertEqual(W.listen_on_other_network(fwds, "1.2.3.4", "orcabr0"), "lxdbr0")
        self.assertIsNone(W.listen_on_other_network(fwds, "1.2.3.4", "lxdbr0"))

    def test_all_forwards_skips_networks_without_forwards(self):
        from orcastra_core.proc import Result
        from orcastra_full_install.lxd import Lxd

        nets = [{"name": "lxdbr0", "type": "bridge", "managed": True},
                {"name": "ovn0", "type": "ovn", "managed": True},
                {"name": "uplink", "type": "physical", "managed": True},
                {"name": "eth0", "type": "physical", "managed": False}]
        fwd = {"listen_address": "1.2.3.4", "config": {}, "ports": []}
        asked = []

        class P:
            def run(self, argv, **kw):
                path = argv[-1].split("?")[0]
                asked.append(path)
                if path == "/1.0/networks":
                    return Result(0, json.dumps(nets), "", argv)
                if path == "/1.0/networks/uplink/forwards":
                    return Result(1, "", 'Error: Network driver "physical" does not support forwards', argv)
                return Result(0, json.dumps([fwd]), "", argv)

        got = Lxd(P(), None, "orcastra", lxc="lxc").all_forwards()
        self.assertEqual([f["network"] for f in got], ["lxdbr0", "ovn0"])
        self.assertNotIn("/1.0/networks/uplink/forwards", asked)

    def test_leases(self):
        owners = W.lease_owners([{"address": "10.77.0.11", "hostname": "orca-vault", "project": "orcastra"},
                                 {"address": "10.77.0.20", "hostname": "web", "project": "default"},
                                 {"address": "fd42::1", "hostname": "x"}])
        self.assertIsNone(W.ip_taken(owners, "10.77.0.11", "orcastra"))  # our own, re-run
        self.assertEqual(W.ip_taken(owners, "10.77.0.20", "orcastra"), "default/web")
        self.assertEqual(W.default_ip("10.77.0.1/24", "cmp"), "10.77.0.14")


if __name__ == "__main__":
    unittest.main()


class _RemoteAnswer:
    def __init__(self, out, ok=True):
        self.out, self.ok, self.err, self.rc = out, ok, "", 0 if ok else 1


class KeepRunningRelease(unittest.TestCase):
    """A re-run never takes the CMP back to a release older than the one running.

    The upgrade file moves a Full deployment to a newer release and the database with it; a re-run
    that redeployed the release stored by the first install would start a backend that cannot read
    that database. A version this installer does not know is never guessed at either."""

    def _ctx(self, running, wanted, explicit=()):
        from _fakes import FakeCtx
        from orcastra_full_install.phases import p02_wizard as W2
        ctx = FakeCtx(values={"CMP_VERSION": wanted}, artifacts={"instances": {"cmp": {}}})
        ctx.explicit = set(explicit)
        image = f"{T.CMP_REGISTRY_REPO}:backend-{running}" if running else ""
        ctx.remote = lambda role: type("R", (), {"run": lambda self, *a, **k: _RemoteAnswer(image)})()
        return ctx, W2

    def test_a_stored_older_release_follows_the_running_one(self):
        ctx, W2 = self._ctx(T.CMP_RELEASES[0], T.CMP_RELEASES[1])
        W2._keep_running_release(ctx)
        self.assertEqual(ctx.values["CMP_VERSION"], T.CMP_RELEASES[0])

    def test_an_explicit_older_release_is_refused(self):
        ctx, W2 = self._ctx(T.CMP_RELEASES[0], T.CMP_RELEASES[1], explicit={"CMP_VERSION"})
        with self.assertRaises(InstallError):
            W2._keep_running_release(ctx)

    def test_a_running_release_this_installer_does_not_know_is_refused(self):
        ctx, W2 = self._ctx("9.9.9", T.CMP_RELEASES[0])
        with self.assertRaises(InstallError):
            W2._keep_running_release(ctx)

    def test_an_upgrade_and_a_fresh_host_go_ahead(self):
        ctx, W2 = self._ctx(T.CMP_RELEASES[1], T.CMP_RELEASES[0])
        W2._keep_running_release(ctx)
        self.assertEqual(ctx.values["CMP_VERSION"], T.CMP_RELEASES[0])
        fresh, _ = self._ctx("", T.CMP_RELEASES[0])
        fresh.state.artifacts.clear()
        W2._keep_running_release(fresh)
        self.assertEqual(fresh.values["CMP_VERSION"], T.CMP_RELEASES[0])

    def test_latest_after_the_upgrade_file_is_no_change(self):
        # state.json keeps the first install's release; the upgrade file moved the CMP on, and
        # `CMP_VERSION=latest` from the documented answer file now names what already runs
        ctx, W2 = self._ctx(T.CMP_RELEASES[0], T.CMP_RELEASES[0], explicit={"CMP_VERSION"})
        self.assertEqual(W2._frozen_changes(ctx, {"CMP_VERSION": T.CMP_RELEASES[1]}), [])

    def test_a_running_release_this_installer_does_not_know_is_left_to_the_release_guard(self):
        ctx, W2 = self._ctx("9.9.9", T.CMP_RELEASES[0], explicit={"CMP_VERSION"})
        self.assertEqual(W2._frozen_changes(ctx, {"CMP_VERSION": T.CMP_RELEASES[1]}), [])
        with self.assertRaises(InstallError):
            W2._keep_running_release(ctx)

    def test_a_release_other_than_the_running_one_is_still_a_change(self):
        ctx, W2 = self._ctx(T.CMP_RELEASES[1], T.CMP_RELEASES[0], explicit={"CMP_VERSION"})
        self.assertEqual(W2._frozen_changes(ctx, {"CMP_VERSION": T.CMP_RELEASES[1]}), ["CMP_VERSION"])

    def test_without_a_running_backend_the_record_decides(self):
        ctx, W2 = self._ctx("", T.CMP_RELEASES[0], explicit={"CMP_VERSION"})
        self.assertEqual(W2._frozen_changes(ctx, {"CMP_VERSION": T.CMP_RELEASES[1]}), ["CMP_VERSION"])

    def test_a_cmp_version_change_points_at_the_upgrade_guide_never_at_uninstall(self):
        from orcastra_full_install.phases import p02_wizard as W2
        only = W2._frozen_remediation(["CMP_VERSION"])
        self.assertNotIn("uninstall", only)
        self.assertIn("upgrading.md", only)
        mixed = W2._frozen_remediation(["IP_CMP", "CMP_VERSION"])
        self.assertIn("uninstall", mixed)
        self.assertIn("upgrading.md", mixed)
        self.assertIn("uninstall", W2._frozen_remediation(["IP_CMP"]))

    def test_latest_is_the_stable_release(self):
        self.assertEqual(T.CMP_LATEST, "1.1.0")
        self.assertNotIn("-RC", T.CMP_LATEST)


class AuthentikUpgradeSteps(unittest.TestCase):
    """authentik is taken one release series at a time, each at its newest patch."""

    def setUp(self):
        from orcastra_full_install.phases import p10_authentik
        self.steps = p10_authentik.upgrade_steps

    def test_a_fresh_install_goes_straight_to_the_pin(self):
        self.assertEqual(self.steps(None, "2026.8.7"), ["2026.8.7"])

    def test_the_old_pin_steps_through_every_series(self):
        self.assertEqual(self.steps("2025.10.3", "2026.8.7"),
                         ["2025.12.6", "2026.2.7", "2026.5.10", "2026.8.7"])

    def test_a_middle_series_skips_what_it_already_passed(self):
        self.assertEqual(self.steps("2026.2.1", "2026.8.7"), ["2026.5.10", "2026.8.7"])

    def test_a_patch_within_the_series_is_one_step(self):
        self.assertEqual(self.steps("2026.8.2", "2026.8.7"), ["2026.8.7"])
        self.assertEqual(self.steps("2026.8.7", "2026.8.7"), ["2026.8.7"])

    def test_a_downgrade_or_an_unknown_older_series_is_refused(self):
        from orcastra_core.errors import InstallError
        with self.assertRaises(InstallError):
            self.steps("2026.11.0", "2026.8.7")
        with self.assertRaises(InstallError):
            self.steps("2025.8.1", "2026.8.7")
        with self.assertRaises(InstallError):
            self.steps("garbage", "2026.8.7")


class VaultTls(unittest.TestCase):
    """Vault listens on TLS from its own CA once the CMP release can verify it, and only then."""

    def test_the_gate_follows_the_cmp_release(self):
        from orcastra_full_install import topology as T
        self.assertFalse(T.cmp_trusts_vault_tls("1.0.2"))
        self.assertFalse(T.cmp_trusts_vault_tls("1.1.0-RC1"))
        self.assertTrue(T.cmp_trusts_vault_tls("1.1.0"))
        self.assertTrue(T.cmp_trusts_vault_tls("1.1.1"))
        self.assertEqual(T.cmp_trusts_vault_tls("latest"), T.cmp_trusts_vault_tls(T.CMP_LATEST))

    def test_the_listener_matches_the_gate(self):
        from orcastra_full_install.phases import p09_vault
        tls = p09_vault.render_hcl("10.77.0.11", True)
        self.assertIn('api_addr      = "https://10.77.0.11:8200"', tls)
        self.assertIn('tls_cert_file   = "/opt/vault/tls/vault.pem"', tls)
        self.assertIn('tls_min_version = "tls12"', tls)
        self.assertNotIn("tls_disable", tls)
        plain = p09_vault.render_hcl("10.77.0.11", False)
        self.assertIn("tls_disable     = 1", plain)
        self.assertIn('api_addr      = "http://10.77.0.11:8200"', plain)

    def test_the_cmp_env_follows_the_gate(self):
        from _fakes import FakeCtx
        for version, scheme, cacert in (("1.0.2", "http", ""), ("1.1.0", "https", "/app/config/vault-ca.pem")):
            ctx = FakeCtx(values={"CMP_VERSION": version})
            ctx.sizes = {"cmp": {"cpu": 2, "mem": 4}}
            ctx.issuer = "http://192.0.2.10:9000/application/o/orcastra-dashboard/"
            for key in ("cmp_postgres_password", "vault_dashboard_token", "cmp_redis_encryption_key", "cmp_secret_key",
                        "oidc_client_id", "oidc_client_secret", "authentik_api_token", "cmp_nextauth_secret",
                        "fluentbit_password"):
                ctx.secrets.data[key] = "x"
            out = cmp_render.overrides(ctx)
            self.assertEqual(out["VAULT_ADDR"], f"{scheme}://{IPS['vault']}:8200")
            self.assertEqual(out["VAULT_CACERT"], cacert)

    def test_the_client_speaks_the_listener_the_state_records(self):
        from _fakes import FakeCtx
        from orcastra_full_install import vault_api
        ctx = FakeCtx()
        ctx.path = lambda *parts: "/".join(("/var/lib/orcastra",) + parts)
        self.assertEqual(vault_api.address(ctx), f"http://{IPS['vault']}:8200")
        ctx.state.set_artifact("vault_tls", True)
        self.assertEqual(vault_api.address(ctx), f"https://{IPS['vault']}:8200")
        self.assertEqual(vault_api.tls_ca_path(ctx), "/var/lib/orcastra/pki/vault/ca.pem")


class PinDrift(unittest.TestCase):
    """A newer installer upgrades what an earlier one deployed, instead of skipping finished phases."""

    def _ctx(self, pins=None, vault_tls=None, version="1.0.2", done=("vault", "authentik", "opensearch", "vault-logging", "cmp")):
        from _fakes import FakeCtx, FakeState
        artifacts = {"instances": ["orca-vault"]}
        if pins is not None:
            artifacts["pins"] = pins
        if vault_tls is not None:
            artifacts["vault_tls"] = vault_tls
        ctx = FakeCtx(values={"CMP_VERSION": version})
        ctx.state = FakeState(artifacts=artifacts, phases={p: "done" for p in done})
        ctx.state.set_phase = lambda name, status: ctx.state.phases.__setitem__(name, status)
        return ctx

    def test_a_deployment_from_before_the_record_reopens_every_pinned_phase_once(self):
        from orcastra_full_install import drift
        ctx = self._ctx()
        reopened = drift.reopen(ctx)
        self.assertEqual([p for p, _, _ in reopened], ["vault", "authentik", "opensearch", "vault-logging"])
        self.assertTrue(all(have is None for _, have, _ in reopened))
        self.assertEqual(ctx.state.phases["authentik"], "pending")
        self.assertEqual(ctx.state.phases["cmp"], "done", "the CMP release is the upgrade guide's, not this")
        for phase, _, _ in reopened:
            drift.record(ctx, phase)
        self.assertEqual(ctx.state.artifact("pins"), {k: T.PINS[k] for k, _ in drift.OWNERS})
        ctx.state.phases.update({p: "done" for p, _, _ in reopened})
        self.assertEqual(drift.reopen(ctx), [], "the next run finds nothing to upgrade")

    def test_only_the_component_whose_pin_moved_is_reopened(self):
        from orcastra_full_install import drift
        pins = {k: T.PINS[k] for k, _ in drift.OWNERS}
        pins["authentik"] = "2026.5.10"
        ctx = self._ctx(pins=pins)
        self.assertEqual(drift.reopen(ctx), [("authentik", "2026.5.10", T.PINS["authentik"])])
        self.assertEqual(ctx.state.phases["vault"], "done")

    def test_a_phase_not_yet_finished_is_left_to_the_normal_order(self):
        from orcastra_full_install import drift
        ctx = self._ctx(done=("vault",))
        self.assertEqual([p for p, _, _ in drift.reopen(ctx)], ["vault"])

    def test_vault_turns_tls_on_once_the_cmp_release_verifies_it(self):
        from orcastra_full_install import drift
        pins = {k: T.PINS[k] for k, _ in drift.OWNERS}
        self.assertEqual(drift.reopen(self._ctx(pins=pins, vault_tls=False, version="1.0.2")), [])
        ctx = self._ctx(pins=pins, vault_tls=False, version="1.1.0")
        self.assertEqual(drift.reopen(ctx), [("vault", "http", "https")])
        self.assertEqual(ctx.state.phases["vault"], "pending")
        self.assertEqual(drift.reopen(self._ctx(pins=pins, vault_tls=True, version="1.1.0")), [])

    def test_a_dry_run_reports_and_changes_nothing(self):
        from orcastra_full_install import drift
        ctx = self._ctx()
        self.assertTrue(drift.reopen(ctx, apply=False))
        self.assertTrue(all(s == "done" for s in ctx.state.phases.values()))

    def test_no_deployment_no_drift(self):
        from orcastra_full_install import drift
        ctx = self._ctx()
        ctx.state.artifacts.pop("instances")
        self.assertEqual(drift.reopen(ctx), [])


class GuideImagesFollowThePins(unittest.TestCase):
    """The compose the installer renders comes from the guide; a pin the guide does not carry is a
    pin the deployment never gets, while the run reports it as installed."""

    def test_the_opensearch_compose_runs_the_pinned_release(self):
        import re
        from orcastra_full_install import os_render
        text = os_render.compose(2)
        self.assertEqual(set(re.findall(r"opensearchproject/opensearch:([0-9.]+)", text)), {T.PINS["opensearch"]})
        self.assertEqual(set(re.findall(r"opensearchproject/opensearch-dashboards:([0-9.]+)", text)),
                         {T.PINS["opensearch_dashboards"]})
        self.assertIn(T.PINS["opensearch"], os_render.IMAGE)
        self.assertIn(T.PINS["opensearch_dashboards"], os_render.DASHBOARDS_IMAGE)

    def test_no_guide_block_names_another_opensearch_release(self):
        import re
        from orcastra_full_install import _blocks
        for name in dir(_blocks):
            text = getattr(_blocks, name)
            if isinstance(text, str):
                for repo, tag in re.findall(r"opensearchproject/([a-z-]+):([0-9.]+)", text):
                    pin = T.PINS["opensearch_dashboards" if repo == "opensearch-dashboards" else "opensearch"]
                    self.assertEqual(tag, pin, f"{name} names {repo}:{tag}")


class ProviderGrantTypes(unittest.TestCase):
    """authentik 2026.x accepts only the grants a provider lists; one created without them lists none."""

    def test_a_new_provider_lists_exactly_what_the_cmp_uses(self):
        self.assertEqual(authentik_api.grant_types(None), ["authorization_code", "refresh_token"])
        self.assertEqual(authentik_api.grant_types({"grant_types": []}), ["authorization_code", "refresh_token"])

    def test_an_upgraded_provider_keeps_what_it_allowed(self):
        self.assertEqual(authentik_api.grant_types({"grant_types": ["authorization_code", "implicit"]}),
                         ["authorization_code", "implicit", "refresh_token"])


class AuthorizeAnswer(unittest.TestCase):
    """verify follows the authorize redirect: a refusal comes straight back with error=."""

    def _opener(self, status, location):
        import urllib.error

        class Opener:
            def open(self, url, timeout=None):
                raise urllib.error.HTTPError(url, status, "redirect", {"Location": location}, None)
        return Opener()

    def test_a_login_flow_is_a_pass(self):
        from orcastra_full_install import verify_app
        answer = verify_app.authorize_answer(self._opener(302, "/if/flow/default-authentication-flow/?next=%2F"), "http://x/authorize")
        self.assertTrue(answer.startswith("login"), answer)

    def test_an_error_sent_back_to_the_cmp_is_a_refusal(self):
        from orcastra_full_install import verify_app
        back = "http://192.0.2.10:4321/api/auth/callback/authentik?error=invalid_request&error_description=Invalid+grant_type"
        answer = verify_app.authorize_answer(self._opener(302, back), "http://x/authorize")
        self.assertTrue(answer.startswith("refused: invalid_request"), answer)


class AuthentikDatabaseLog(unittest.TestCase):
    """The bundled Authentik database logs an error without the row that failed."""

    def test_postgres_runs_with_terse_error_verbosity(self):
        path = os.path.join(INSTALLER, "orcastra_full_install", "assets", "authentik", "compose.yml")
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        block = text.split("\n  postgresql:\n", 1)[1].split("\n  server:\n", 1)[0]
        # At the default verbosity DETAIL repeats the failing key or row: user emails.
        self.assertRegex(block, r"command:\n    - postgres\n    - -c\n    - log_error_verbosity=terse\n")


class PullLimit(unittest.TestCase):
    """A pull Docker Hub refuses for its limit says so, in either wording Docker prints."""

    def remediation(self, err):
        class Refused:
            name = "orca-authentik"

            def run(self, *_a, **_kw):
                return _RemoteAnswer(err, ok=False)

        with self.assertRaises(DockerError) as caught:
            compose.pull(Refused(), "/opt/orcastra/authentik", "authentik")
        return caught.exception.remediation

    def test_both_wordings_name_the_limit(self):
        by_tag = "toomanyrequests: You have reached your unauthenticated pull rate limit."
        by_digest = ("unexpected status from HEAD request to https://registry-1.docker.io/v2/library/postgres/"
                     "manifests/sha256:38fc: 429 Too Many Requests")
        for err in (by_tag, by_digest):
            with self.subTest(err=err):
                self.assertIn("anonymous pull limit", self.remediation(err))

    def test_another_failure_keeps_the_network_hint(self):
        self.assertIn("Check DNS", self.remediation("dial tcp: lookup registry-1.docker.io: no such host"))
