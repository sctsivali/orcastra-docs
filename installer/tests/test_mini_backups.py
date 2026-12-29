"""Which backup a rollback takes, which image reads the volumes, and what a failed backup leaves running."""
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from orcastra_core.errors import InstallError  # noqa: E402
from orcastra_mini_install import backups as B  # noqa: E402
from orcastra_mini_install import upgrade as U  # noqa: E402

OLD, NEW = "postgres:17-alpine", "postgres:17.12-alpine@sha256:" + "0" * 64


class Log:
    def __init__(self):
        self.lines = []

    def __getattr__(self, _level):
        return lambda *args: self.lines.append(" ".join(map(str, args)))


class Docker:
    """Only the images in `local` are on the host, and no registry answers."""

    def __init__(self, local, fails=""):
        self.local, self.fails, self.calls = set(local), fails, []

    def run(self, argv, **_kw):
        self.calls.append(argv)
        ok = True
        if argv[:3] == ["docker", "image", "inspect"]:
            ok = argv[3] in self.local
        elif argv[:2] == ["docker", "run"]:
            image = argv[argv.index("--entrypoint") + 2]
            ok = image in self.local and not (self.fails and self.fails in " ".join(argv))
            into = next((a[:-3] for a in argv if a.endswith(":/b")), None)
            name = next((a for a in argv if a.startswith("/b/")), None)
            if ok and into and name:
                open(os.path.join(into, os.path.basename(name)), "w").close()
        return SimpleNamespace(ok=ok, out="1024 /v", err="", combined="" if ok else "pull access denied")


def context(root, docker, version="1.1.0", image=NEW):
    install = os.path.join(root, "install")
    os.makedirs(install, exist_ok=True)
    env, compose = os.path.join(install, ".env"), os.path.join(install, "docker-compose.yml")
    with open(env, "w") as fh:
        fh.write(f"APP_VERSION={version}\nCONTAINER_PREFIX=qa-lab\nHTTPS_PORT=6969\n")
    with open(compose, "w") as fh:
        fh.write(f"services:\n  postgres:\n    image: {image}\n  redis:\n    image: redis:8\n")
    return SimpleNamespace(
        install_dir=install, env_path=env, compose_path=compose, config_dir=os.path.join(install, "config"),
        project="qa-lab", https_port=6969, cfg={}, dry_run=False, log=Log(), proc=docker, prompt=None,
        flags=SimpleNamespace(version_tag=version, assume_yes=True, no_pull=True),
        compose_argv=lambda *args: ["docker", "compose", "-p", "qa-lab", *args])


def backup(ctx, name, version, **more):
    path = os.path.join(ctx.install_dir, "backups", name)
    os.makedirs(path)
    B.write_manifest(path, from_version=version, to_version="1.1.0", project="qa-lab", volumes=["postgres-data"], **more)
    with open(os.path.join(path, "postgres-data.tar"), "w") as fh:
        fh.write("x")
    return path


class WhichBackup(unittest.TestCase):
    def rolled_back(self, names, which="latest"):
        with tempfile.TemporaryDirectory() as root:
            ctx = context(root, Docker([NEW]))
            for name, version in names:
                backup(ctx, name, version)
            with mock.patch.object(U, "_restore") as restore, mock.patch.object(U, "_vault_sealed", return_value=True):
                U.run_rollback(ctx, which)
            return os.path.basename(restore.call_args[0][1]), " ".join(ctx.log.lines)

    FIRST, AGAIN = ("1-1.0.0-to-1.1.0", "1.0.0"), ("2-1.1.0-to-1.1.0", "1.1.0")

    def test_a_repeated_upgrade_does_not_hide_the_release_before(self):
        name, said = self.rolled_back([self.FIRST, self.AGAIN])
        self.assertEqual(name, self.FIRST[0])
        self.assertIn(self.AGAIN[0], said)

    def test_the_newest_of_an_earlier_release_wins(self):
        self.assertEqual(self.rolled_back([("0-1.0.0-RC1-to-1.0.0", "1.0.0-RC1"), self.FIRST])[0], self.FIRST[0])

    def test_with_only_its_own_backups_the_newest_is_restored(self):
        self.assertEqual(self.rolled_back([("0-1.1.0-to-1.1.0", "1.1.0"), self.AGAIN])[0], self.AGAIN[0])

    def test_a_name_is_taken_as_given(self):
        self.assertEqual(self.rolled_back([self.FIRST, self.AGAIN], self.AGAIN[0])[0], self.AGAIN[0])


class WhichImage(unittest.TestCase):
    def test_the_database_image_of_the_deployment_reads_the_volumes(self):
        with tempfile.TemporaryDirectory() as root:
            ctx = context(root, Docker([NEW]))
            dest = os.path.join(root, "b")
            os.makedirs(dest)
            for short in B.VOLUMES:
                open(os.path.join(dest, f"{short}.tar"), "w").close()
            self.assertEqual(B.snapshot_volumes(ctx, dest), list(B.VOLUMES))
            self.assertGreater(B.volumes_size_bytes(ctx), 0)
            B.restore_volumes(ctx, dest)

    def test_a_restore_uses_the_image_the_backup_was_taken_with(self):
        # The new compose is in place, and pulling its images is what failed.
        with tempfile.TemporaryDirectory() as root:
            ctx = context(root, Docker([OLD]))
            B.restore_volumes(ctx, backup(ctx, "1", "1.0.0", tool_image=OLD))


class AFailedBackup(unittest.TestCase):
    def test_the_stack_is_started_again(self):
        with tempfile.TemporaryDirectory() as root:
            docker = Docker([NEW], fails="redis-data.tar")
            ctx = context(root, docker)
            with mock.patch.object(U, "compose_ps", return_value=[]), \
                    mock.patch.object(U, "service_state", return_value=("running", "healthy")), \
                    mock.patch.object(U, "_vault_sealed", return_value=False), \
                    mock.patch.object(U, "_identities_to_map", return_value=None), \
                    mock.patch.object(U, "_start_vault_first", return_value=True) as vault, \
                    mock.patch.object(B, "dump_database"), mock.patch.object(B, "archive_files"):
                with self.assertRaises(InstallError):
                    U.run_upgrade(ctx)
            actions = [c[4] for c in docker.calls if c[:2] == ["docker", "compose"]]
            self.assertEqual(actions, ["stop", "up"])
            vault.assert_called_once()


if __name__ == "__main__":
    unittest.main()
