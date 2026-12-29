"""An authentik upgrade that stops half way: what is left running, and what the next run does.

Each step writes the new tag to .env before that version has ever started, so .env alone cannot
say which version the database is at. A run that took it for the running version would skip the
series it never ran.
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from orcastra_core.errors import DockerError  # noqa: E402
from orcastra_full_install.phases import p10_authentik as P  # noqa: E402

OLD, FIRST = "2025.10.3", "2025.12.6"
STEPS = [FIRST, "2026.2.7", "2026.5.10", "2026.8.7"]


class Answer:
    def __init__(self, out="", ok=True, err=""):
        self.out, self.ok, self.err = out, ok, err


class State:
    def __init__(self, **artifacts):
        self.data = dict(artifacts)

    def artifact(self, name, default=None):
        return self.data.get(name, default)

    def set_artifact(self, name, value):
        self.data[name] = value

    def drop_artifact(self, name):
        self.data.pop(name, None)


class Remote:
    """orca-authentik as the phase sees it: .env, the media folder, and every command in order."""

    name = "orca-authentik"

    def __init__(self, tag, media=True, refuse=None):
        self.tag, self.media, self.refuse, self.log = tag, media, refuse, []

    def run(self, script, check=True, timeout=None, what="", **_kw):
        if script.startswith("sed -n 's/^AUTHENTIK_TAG"):
            return Answer(f"{self.tag}\n")
        self.log.append(script)
        if self.refuse and self.refuse in script and "pull" in script:
            return Answer(ok=False, err="429 Too Many Requests")
        if " down " in script:
            self.media = False
        return Answer("/backups/dump.sql.gz\n")

    def ok(self, _script, timeout=120):
        return self.media

    def same_content(self, _path, _body):
        return False

    def write(self, path, body, **_kw):
        self.log.append(f"write {path}")
        if path.endswith("/.env"):
            self.tag = body.split("AUTHENTIK_TAG=", 1)[1].split("\n", 1)[0]


class Interrupted(unittest.TestCase):
    def deploy(self, remote, state=None, dies_at=None):
        ctx = mock.Mock()
        ctx.state = state or State()
        ctx.remote = lambda _role: remote
        ctx.ip = lambda role: {"authentik": "10.77.0.12", "cmp": "10.77.0.14"}[role]
        ctx.secrets.get = lambda key: key
        ran = []

        def healthy(_r, _dir, _project, services, **_kw):
            if "server" in services:
                ran.append(remote.tag)
                if remote.tag == dies_at:
                    raise DockerError("Services not healthy")

        with mock.patch.object(P.compose, "wait_healthy", healthy), \
                mock.patch.object(P, "wait_until", lambda *_a, **_kw: True):
            try:
                P._deploy(ctx)
            except DockerError:
                pass
        return ctx.state, ran

    def test_nothing_is_touched_until_every_image_is_here(self):
        remote = Remote(OLD, refuse="2026.8.7")
        self.deploy(remote)
        self.assertEqual(remote.tag, OLD)
        self.assertEqual([c for c in remote.log if c.startswith("write") or " down " in c or " up " in c], [])

    def test_every_image_of_every_step_is_pulled_first(self):
        remote = Remote(OLD)
        _state, ran = self.deploy(remote)
        self.assertEqual(ran, STEPS)
        first = next(c for c in remote.log if "docker pull" in c)
        for tag in STEPS:
            self.assertIn(f"ghcr.io/goauthentik/server:{tag}", first)
        self.assertIn("docker.io/library/postgres:16", first)
        # Docker Hub can refuse even the check of an image that is already here, and by then the
        # old version is down: once the images are in, no step asks the registry again.
        self.assertEqual([c for c in remote.log if " pull" in c and c != first], [])

    def test_a_step_that_never_came_up_is_run_again(self):
        remote = Remote(OLD)
        state, _ran = self.deploy(remote, dies_at=FIRST)
        self.assertEqual(remote.tag, FIRST)
        _state, ran = self.deploy(remote, state)
        self.assertEqual(ran, STEPS)

    def test_a_later_step_resumes_at_that_step(self):
        remote = Remote(OLD)
        state, _ran = self.deploy(remote, dies_at="2026.5.10")
        _state, ran = self.deploy(remote, state)
        self.assertEqual(ran, ["2026.5.10", "2026.8.7"])

    def test_the_last_step_is_not_taken_for_done(self):
        remote = Remote(OLD)
        state, _ran = self.deploy(remote, dies_at="2026.8.7")
        dumps = len([c for c in remote.log if "pg_dump" in c])
        state, ran = self.deploy(remote, state)
        self.assertEqual(ran, ["2026.8.7"])
        self.assertEqual(len([c for c in remote.log if "pg_dump" in c]), dumps + 1)

    def test_a_finished_upgrade_leaves_no_mark(self):
        # An operator may move authentik by hand later; a stale mark would then step it backwards.
        state, _ran = self.deploy(Remote(OLD))
        self.assertIsNone(state.artifact("authentik_step"))
        remote = Remote("2026.5.10", media=False)
        _state, ran = self.deploy(remote, State(authentik_step={"from": OLD, "to": FIRST}))
        self.assertEqual(ran, ["2026.8.7"])

    def test_the_dump_starts_the_database_and_never_leaves_half_a_file(self):
        remote = Remote(OLD)
        self.deploy(remote)
        dump = next(c for c in remote.log if "pg_dump" in c)
        self.assertLess(dump.index("up -d --wait postgresql"), dump.index("pg_dump"))
        self.assertRegex(dump, r"gzip > \"\$f\.part\" && mv \"\$f\.part\" \"\$f\"")

    def test_a_fresh_install_has_nothing_to_dump_or_pull_ahead(self):
        remote = Remote("")
        remote.media = False
        _state, ran = self.deploy(remote)
        self.assertEqual(ran, ["2026.8.7"])
        self.assertEqual([c for c in remote.log if "pg_dump" in c or "docker pull" in c], [])


if __name__ == "__main__":
    unittest.main()
