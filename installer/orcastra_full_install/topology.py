"""Fixed facts about the deployment shape: the four instances, their sizing profiles, the
ports each one serves, and the pinned versions of everything the installer pulls."""
from __future__ import annotations

from typing import Dict

# Launch order matters: the stores come up before the CMP that depends on them.
ROLES = ("vault", "authentik", "opensearch", "cmp")
PREFIX = "orca-"
PROJECT_DEFAULT = "orcastra"
PROFILE = "orcastra"
DEPLOY_DIR = "/var/lib/orcastra"
REMOTE_DIR = "/opt/orcastra"          # compose project dir inside each instance
COMPOSE_PROJECT = "orcastra"
TAG_KEY = "user.orcastra.role"        # set on every instance we create
# LXD refuses to delete a protected instance from any client, the CMP managing this very host
# or cluster included, until the flag is cleared (uninstall does that first)
PROTECT_KEY = "security.protection.delete"

IMAGE_DEFAULT = "ubuntu:24.04"
CMP_REGISTRY_REPO = "svlct/orcastra-dashboard"   # tags backend-<version>, frontend-<version>

PINS = {
    "authentik": "2026.8.7",
    "vault_apt": "2.2.2-1",
    "fluentbit_apt": "5.2.1",
    "opensearch": "3.10.1",
    # Dashboards ships fewer patch releases; it runs with any OpenSearch of the same minor.
    "opensearch_dashboards": "3.10.0",
    "cloudflared": "2026.12.0",
}

# authentik upgrades one release series at a time (docs.goauthentik.io/docs/install-config/upgrade),
# so an existing install steps through every series between its own and the pin, each at its newest
# patch. Oldest first; the first entry is the oldest series this installer ever deployed.
AUTHENTIK_SERIES = ("2025.10.4", "2025.12.6", "2026.2.7", "2026.5.10", "2026.8.7")
# From 2025.12 authentik keeps its files under /data, and the old ./media moves to ./data/media.
AUTHENTIK_DATA_SINCE = (2025, 12)

# cloudflared from the GitHub release (immutable), not Cloudflare's apt repo, which only keeps
# the newest build, so a pin there would break the next time Cloudflare publishes
CLOUDFLARED_DEB_SHA256 = {
    "amd64": "463f9762f77350d19cccfa2e8a518f7d69465af9532ef68427c6d1f740c5417d",
    "arm64": "d31aef9629b7cd0157baba418cb56f62ef1100e4fca4509cbb6c84ff392f7efe",
}

# Releases this installer can deploy, newest first, each with its embedded release compose
# (verified by sha256 before use). "latest" means the first entry. Releases before
# 1.0.0-RC4-hotfix1 are not offered: their frontend healthcheck follows the sign-in redirect
# to the public URL, so autoheal restarts the frontend in a loop.
CMP_COMPOSE_SHA256 = {
    "1.1.0": "5fa12fb7c39e3f874336f6fc95c022d46c5ba2209a6afc88701683d1e9f92843",
    "1.0.2": "a89880fc46c0cd5c0e8154da84998ac37a6d6385477c1bedeb6e0cc86168d387",
    "1.0.1": "a89880fc46c0cd5c0e8154da84998ac37a6d6385477c1bedeb6e0cc86168d387",
    "1.0.0": "a89880fc46c0cd5c0e8154da84998ac37a6d6385477c1bedeb6e0cc86168d387",
    "1.0.0-RC4-hotfix3": "708e22e40adf832148e6db1ee2483a8cc197ff514257b7aaa493606c96e70f40",
    "1.0.0-RC4-hotfix2": "708e22e40adf832148e6db1ee2483a8cc197ff514257b7aaa493606c96e70f40",
    "1.0.0-RC4-hotfix1": "708e22e40adf832148e6db1ee2483a8cc197ff514257b7aaa493606c96e70f40",
}
CMP_RELEASES = tuple(CMP_COMPOSE_SHA256)
CMP_LATEST = CMP_RELEASES[0]
CMP_VERSION_DEFAULT = "latest"


def resolve_version(value: str) -> str:
    return CMP_LATEST if value in ("", "latest") else value


# The first CMP release that verifies Vault's certificate against VAULT_CACERT (its backend
# core/vault_tls.py). Vault listens on TLS only when the CMP it serves can trust it; an older
# release keeps the private-bridge HTTP listener rather than lose Vault altogether.
VAULT_TLS_SINCE = "1.1.0"


def _release_key(version: str):
    """Sortable 1.2.3 and 1.2.3-RC4: a pre-release sorts below its release."""
    import re
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:-([A-Za-z]+)[.-]?(\d*))?", version or "")
    if not m:
        return (0, 0, 0), 0, 0
    major, minor, patch, label, number = m.groups()
    return (int(major), int(minor), int(patch)), (0 if label else 1), int(number or 0)


def cmp_trusts_vault_tls(version: str) -> bool:
    return _release_key(resolve_version(version)) >= _release_key(VAULT_TLS_SINCE)


# vCPU, memory GiB, root disk GiB. "production" is the guide's recommendation
# (docs/getting-started/prerequisites.md), "compact" fits a 16 GB lab host.
SIZING: Dict[str, Dict[str, Dict[str, int]]] = {
    "production": {
        "authentik": {"cpu": 2, "mem": 4, "disk": 40},
        "vault": {"cpu": 2, "mem": 2, "disk": 20},
        "opensearch": {"cpu": 4, "mem": 16, "disk": 100},
        "cmp": {"cpu": 4, "mem": 8, "disk": 60},
    },
    "compact": {
        "authentik": {"cpu": 2, "mem": 3, "disk": 20},
        "vault": {"cpu": 1, "mem": 1, "disk": 10},
        "opensearch": {"cpu": 2, "mem": 6, "disk": 40},
        "cmp": {"cpu": 2, "mem": 4, "disk": 30},
    },
}
MIN_SIZE = {
    "authentik": {"cpu": 1, "mem": 2, "disk": 15},
    "vault": {"cpu": 1, "mem": 1, "disk": 8},
    "opensearch": {"cpu": 2, "mem": 4, "disk": 30},
    "cmp": {"cpu": 2, "mem": 3, "disk": 25},
}

# Public (browser-facing) services and their in-instance ports. The host-side port is
# configurable, the target port is fixed by the component.
PUBLIC_PORTS = {
    "authentik": ("authentik", 9000),
    "cmp": ("cmp", 4321),
    "api": ("cmp", 8765),
    "logs": ("opensearch", 5601),
}

# Public hostnames in domain mode (Cloudflare Tunnel): answer key and default prefix per service.
DOMAIN_KEYS = {
    "cmp": ("DOMAIN_CMP", "app"),
    "api": ("DOMAIN_API", "api"),
    "authentik": ("DOMAIN_SSO", "sso"),
    "logs": ("DOMAIN_LOGS", "logs"),
}

# Docker networks inside the instances are allocated from this pool, so the CMP backend can
# trust exactly its own proxies (TRUSTED_PROXY_CIDRS) instead of every RFC1918 range.
DOCKER_POOL = "172.20.0.0/14"

ISSUER_SLUG = "orcastra-dashboard"


def name(role: str) -> str:
    return PREFIX + role


def opensearch_heap_gib(mem_gib: int) -> int:
    """Half the instance memory, capped at 31 GiB (compressed oops), at least 1."""
    return max(1, min(31, mem_gib // 2))


def backend_limits(cpu: int, mem_gib: int) -> Dict[str, str]:
    """CMP backend container caps derived from the instance size, so a small instance never
    gets the compose default of 4g/2 CPUs (OOM or a refused `cpus:`)."""
    cpus = max(1, min(2, cpu - 1 if cpu > 2 else cpu))
    mem = max(1, min(4, mem_gib - 2))
    workers = max(1, min(4, cpus * 2))
    return {"BACKEND_MEM_LIMIT": f"{mem}g", "BACKEND_CPUS": str(cpus),
            "WEB_CONCURRENCY": str(workers)}
