"""Components this installer pins differently from what the deployment runs.

A finished phase is skipped on a re-run, so without this a newer installer would leave every
component at the release the first install pinned. Each phase that installs a pinned component
records the pin it deployed (state artifact "pins"). A run reopens the finished phases whose record
differs from this installer's pin; an install made before the record existed reopens them once.
The reopened phases are the ones `--repair` already re-runs safely: each upgrades in place,
backs up first where the component holds data, and keeps every secret.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from . import topology as T

# Pin key and the phase that installs it, in phase order.
OWNERS: Tuple[Tuple[str, str], ...] = (
    ("vault_apt", "vault"),
    ("authentik", "authentik"),
    ("opensearch", "opensearch"),
    ("opensearch_dashboards", "opensearch"),
    ("fluentbit_apt", "vault-logging"),
)


def record(ctx, phase: str) -> None:
    """After `phase` finished: remember the pin it deployed."""
    keys = [key for key, owner in OWNERS if owner == phase]
    if not keys:
        return
    pins = dict(ctx.state.artifact("pins") or {})
    pins.update({key: T.PINS[key] for key in keys})
    ctx.state.set_artifact("pins", pins)


def reopen(ctx, apply: bool = True) -> List[Tuple[str, Optional[str], str]]:
    """Set back to pending every finished phase whose component this installer pins differently,
    and Vault's when its listener must follow the CMP release. Returns (phase, deployed, wanted);
    deployed is None when the deployment predates the record. apply=False only reports."""
    if not ctx.state.artifact("instances"):
        return []
    pins = ctx.state.artifact("pins") or {}
    reopened = []
    for key, phase in OWNERS:
        have, want = pins.get(key), T.PINS[key]
        if have != want and ctx.state.is_done(phase) and not any(p == phase for p, _, _ in reopened):
            if apply:
                ctx.state.set_phase(phase, "pending")
            reopened.append((phase, have, want))
    # The listener follows the CMP release: an upgraded CMP that verifies Vault's certificate
    # turns TLS on at the next run (p09 then reopens the CMP phase for its VAULT_ADDR and CA).
    want_tls = T.cmp_trusts_vault_tls(ctx.values.get("CMP_VERSION", "latest"))
    have_tls = bool(ctx.state.artifact("vault_tls"))
    if want_tls != have_tls and ctx.state.is_done("vault") and not any(p == "vault" for p, _, _ in reopened):
        if apply:
            ctx.state.set_phase("vault", "pending")
        reopened.append(("vault", "https" if have_tls else "http", "https" if want_tls else "http"))
    return reopened
