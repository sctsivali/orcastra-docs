# Releases

Orcastra Mini releases, newest first. Each release names the Orcastra CMP release it is built on.
The release notice in the dashboard reads the same list from
[`mini-manifest.json`](../releases/mini-manifest.json).

## 1.1.0 {#1-1-0}

Released @MINI_DATE@. A security release, built on CMP 1.1.0. Images
`svlct/orcastra-dashboard-mini:backend-1.1.0` and `svlct/orcastra-dashboard-mini:frontend-1.1.0`;
installer `installer-v1.1.0`.

Upgrade from 1.0.0 with one command: see [Upgrading](upgrading.md).

### Security {#security-1-1-0}

- Revoking or deleting an operator, giving it a lower role, or taking it out of an organization also ends
  the API keys, cluster certificates and access that needed what it lost. Before, those went on working.
  Reactivating the operator does not bring them back.
- Whoever issues a sign-in certificate receives its private key. Removing an operator lists the certificates
  it issued for others and ends them, unless you turn that off.
- The Security section of the [CMP 1.1.0 release notes](https://github.com/sctsivali/orcastra-cmp/releases/tag/v1.1.0) applies, except the part about identity
  provider accounts, which Mini does not use.

### New {#new-1-1-0}

- **Operators** has sections for organizations, access policies and access requests. An operator who registers
  a cluster that is already registered can ask for **View Only** or **Full Access**, and the people who run it answer there.
- [Console links](../operations/console-links.md), [app credentials](../operations/instance-credentials.md) and
  [image export](../operations/image-export.md) for integrations.
- `PUBLIC_CONSOLE_URL` gives console links [an address of their own](configuration.md#an-address-for-console-links),
  where a customer's browser is not asked for a certificate.
- **Settings > Account** shows your sign-ins and recent activity.

### Fixed {#fixed-1-1-0}

- `recover-admin` issues a certificate again. In 1.0.0 every run was refused.
- Over an SSH tunnel, a signed-out page stays on `https://localhost:<port>`.
- A Mini that starts while Vault is sealed reconnects its clusters after the unseal, without a restart.
- `--rollback` with no backup name returns to the release before the running one, also after the upgrade
  was run twice. A backup or rollback needs no registry, and a backup that fails starts the stack again.

### Known limit {#known-limit-1-1-0}

- Certificates issued by operators who were revoked before the upgrade are not ended by it. Check them under
  **Operators** and revoke the ones nobody should hold.

## 1.0.0 {#1-0-0}

Released 2026-11-20. Built on CMP 1.0.2. Images `svlct/orcastra-dashboard-mini:backend-1.0.0` and
`svlct/orcastra-dashboard-mini:frontend-1.0.0`; installer `installer-v1.0.0`.

Upgrade from 1.0.0-RC1 with one command: see [Upgrading](upgrading.md). The upgrade backs up the
database, the deployment files and the data volumes first, and restores them if any step fails.

### New

- Every CMP 1.0.2 feature, except the ones that need an identity provider or OrcaHub: Settings >
  User Groups and OrcaHub federation are hidden. Integration keys, add-ons and MCP work as in CMP.
- Each operator has an email, a role and one or more certificates. Administrators issue any role;
  a Partner issues Tenant certificates for the organizations it runs. Deleting an operator keeps
  its email reserved, and the operator can be restored.
- A session works only with the certificate it was signed in with, and ends on the next request
  after a revoke, a role change or a delete.
- Operators renew their own certificate from My Certificate in the 30 days before it expires, and
  every page shows a notice from 14 days before.
- The first Administrator can enroll on the sign-in page.
- The audit log can be verified, exported as CSV or JSON, and kept for a set number of days.
- The Search box in the header, or Ctrl+K and Cmd+K, finds the pages, instances, projects,
  clusters and operators you can see.
- Host Health checks certificate sign-in and the audit log, and Vault can be unsealed from the
  dashboard after a reboot.
- The installer adds `--upgrade`, `--rollback` and `--backup`, `--no-pull` for hosts without
  registry access, and `--https-bind`, `--uploads-dir` and `--vault-host-port`.

### Changed from 1.0.0-RC1 {#changed-from-rc1}

- Operators sign in with the certificates they have. Each gets an email during the upgrade
  (a mapping you choose, a display name that is an email, or `<name>@users.orcastra.internal`).
- RC1 Partners keep running the organizations they belonged to. A Partner now sees each
  cluster's `default` project and the projects its organizations' tenant policies name.
- Promoting an operator revokes the certificates it holds; issue a new one after the change.
- The backend mounts `config/backend` only; nginx's key and template are no longer visible to it.
- Routine Vault reads by the backend are no longer written to the audit log.

### Fixed from 1.0.0-RC1 {#fixed-from-rc1}

- Cluster display names and other node settings are kept across restarts; the names RC1 lost
  are restored from each cluster's registration.
- An Administrator sees every cluster's instances (RC1 showed an Administrator without
  organization memberships none).

### Known issue {#known-issues}

- Over an SSH tunnel (`--tunnel`, `https://localhost:<port>`), a signed-out page, such as a deep
  link or the page after a session expires, is sent to plain `http://localhost:<port>`, which
  nginx answers with 400. Open `https://localhost:<port>/auth/signin` and choose **Sign In with
  Certificate**. Access by the host's address or name is not affected. Fixed in
  [1.1.0](#1-1-0).

### Installer 1.0.1 {#installer-1-0-1}

Released 2026-12-10. It still installs Mini 1.0.0. The final check now asks nginx, as the
dashboard address, for the sign-in page, its certificate status call and the redirect from a
signed-out page, which must stay on the same HTTPS address. The earlier check accepted any answer
below 500, including the 400 above. Over an SSH tunnel the installer reports the known issue and
finishes. A re-run without `--convenience` reports the Vault mode the install chose.

## 1.0.0-RC1 {#1-0-0-rc1}

Released 2026-06-20. The first release candidate: TLS client-certificate sign-in, a local identity
store and a hash-chained audit log on one host.
