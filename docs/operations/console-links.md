# Console Links for Billing Integrations

**An integration key that holds `console.open` can send a customer straight into the console or a terminal of one instance, without a dashboard account. The key asks for a one-time link, the customer's browser opens it, and the session ends when the key loses access or the session length runs out.**

This is meant for a billing or client-area module (WHMCS, for example) that already knows which instance belongs to which customer. The module asks for the link from its server and redirects the customer's browser to it.

## Availability

CMP 1.1.0 and later, and Orcastra Mini 1.1.0 and later.

---

## What the operator sets up

1. **The dashboard address.** Links point at the dashboard, so the backend must know its public address. `PUBLIC_DASHBOARD_URL` sets it; when it is empty the backend uses `NEXTAUTH_URL`. A public address must be `https://`, because the page sends the link's token to the server. Plain `http://` works only for `localhost`, for an address literal that only your network reaches (a private LAN address or a Tailscale `100.x` address), or with `DEBUG`; such links open only inside that network. Without a usable address, asking for a link answers `503` with `console_links_not_configured`.

    On Orcastra Mini the link opens on the nginx HTTPS port, so the customers who open links must
    reach that port. nginx asks every browser for a client certificate without requiring one: a
    customer whose browser holds client certificates may be asked to pick one, and choosing none
    opens the console. To avoid the question, and to keep customers off the operators' address, give
    links [an address of their own](../mini/configuration.md#an-address-for-console-links).
2. **A key for the integration.** In **Settings > Integrations**, create an API key, tick **`console.open`**, and grant it the cluster with at least `write` and only the projects whose instances the integration may open. No application type gets `console.open` by default, and a key created before capabilities existed (legacy) never holds it.
3. **Optional limits** in the backend environment:

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `INTEGRATION_CONSOLE_LAUNCH_TTL_SECONDS` | 60 | 10 to 300 | How long a link can still be opened |
| `INTEGRATION_CONSOLE_SESSION_MAX_MINUTES` | 240 | 5 to 1440 | The longest an opened console session lasts |

An add-on installation can ask for `console.open` too. Like the other capabilities that reach inside a guest, the organization must have turned guest access on first. See [capabilities](../extensions/capabilities.md).

## Asking for a link

From the integration's server, with the key's two headers:

```bash
curl -sS -X POST "$ORCASTRA_API_URL/api/v1/integrations/console-tickets" \
  -H "X-API-Key-ID: <YOUR_KEY_ID>" \
  -H "X-API-Key-Secret: <YOUR_KEY_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{
        "cluster_id": "<CLUSTER_ID>",
        "project": "<PROJECT>",
        "instance": "<INSTANCE>",
        "kind": "console",
        "subject": {"external_id": "<CLIENT_ID>", "email": "<CLIENT_EMAIL>"}
      }'
```

| Field | Required | Meaning |
|---|---|---|
| `cluster_id`, `project`, `instance` | yes (`project` defaults to `default`) | The one instance the link opens |
| `kind` | yes | `console` for the instance's display or serial console, `terminal` for a shell inside it. A container's `console` shows whatever its own login prompt prints, so ask for `terminal` when the customer should get a shell |
| `console_type` | no | For `kind: console`: `vga` (graphical display, virtual machines only) or `console` (serial). Defaults to `vga` for a virtual machine and `console` for a container |
| `session_minutes` | no | Shorter than the deployment's maximum, if you want. Longer values are capped |
| `subject` | yes, at least one field | Who the customer is in your system: `external_id` (up to 200 characters) and/or `email`. Recorded in the audit and on the Sessions page; it does not grant anything. Control, invisible and text-direction characters are refused |

The answer (`201`):

```json
{
  "launch_url": "https://<YOUR_DASHBOARD>/console-launch#<one-time token>",
  "expires_in": 60,
  "session_max_seconds": 14400,
  "kind": "console",
  "console_type": "vga",
  "cluster_id": "<CLUSTER_ID>",
  "project": "<PROJECT>",
  "instance": "<INSTANCE>",
  "instance_type": "virtual-machine"
}
```

Redirect the customer's browser to `launch_url` right away. Treat it like a password until it is opened: do not log it, store it or email it. Ask for a new link each time the customer clicks.

### Refusals

| Status | When |
|---|---|
| `401` | The key ID or secret is wrong, or the key is revoked, inactive or expired |
| `403` | The key does not hold `console.open` (the message names it), the grant does not cover the cluster with `write` or the project, the project is `default` on a cluster shared with another organization and a partner created the key, the paid term is in retention, or the deployment is in read-only mode |
| `404` | The instance does not exist in that project, or the grant to that cluster is paused |
| `409` | The instance is not running, or it is being migrated |
| `422` | A field is malformed, or `vga` was asked for a container |
| `429` | More than 300 links from this key in a minute. Honour `Retry-After` |
| `503` | The cluster did not answer, links cannot be stored right now, or no dashboard address is configured |

## What the customer sees

The link opens a page with only the console: no sidebar, no dashboard menus, no sign-in. The header shows the instance name, the connection state and when the session ends; in the last ten minutes it counts down. A virtual machine's display has a **Ctrl+Alt+Del** button that asks for confirmation first.

- A link opens once, within `expires_in` seconds. Opening it again, or late, says the link has been used or has expired and asks the customer to open the console again from where they started.
- The token is in the address fragment, which browsers never send to a server, and the page removes it from the address bar and history before doing anything else.
- Reloading the tab reconnects without a new link. Another tab or another browser needs a new link. One link holds at most eight connections at once (two graphical displays' worth); a window past that is told the console is already open elsewhere.
- The page never learns which cluster or project the instance is on: the browser receives only the instance name, and a connection that cannot start says so in one plain sentence.
- Connection drops are retried automatically. When the console cannot come back, the page says why in plain words and never offers a dashboard sign-in.

## What ends a session

Every step (opening the link, each reconnect, and every 60 seconds while the console is open) reads the key again and checks the same things the request did. The console closes when any of these happens:

- the key is revoked, deactivated, deleted or expires;
- the key's secret is rotated (this also voids every link and session it issued);
- `console.open` is withdrawn, or the grant stops covering the cluster or the project;
- the organization's paid term enters retention, or the installation is suspended;
- the instance is deleted, or another instance now has its name (a link records which instance it was minted for, not only the name, and checks it again every minute);
- the instance starts migrating (when it stays in the same cluster and project, the console can reconnect once the move is over; a move to another cluster or project ends the session); or
- the session length runs out.

An operator can also end one connection from **Inventory > Sessions**. The customer is told an operator ended it. The link's session stays valid, so reloading the tab connects again; to keep the customer out, take the key's access away as above.

Except for a migration or a passing outage, an ended session stays ended: giving the key its access back later does not reopen links already handed out. Revoking the key is the way to cut off every customer of an integration at once.

When the dashboard cannot tell customers apart (it reaches the backend without `FORWARD_CLIENT_IP_HEADERS`), console links do not share one address budget: a valid link or session is budgeted per key and per session, and only tokens that name nothing are counted against the address, so junk requests cannot lock out a real customer.

## Audit

| Where | What is recorded |
|---|---|
| Activity log | `integration.instance.console_ticket` for every link asked for (with the subject; refusals included, also from a key without `console.open`), `integration.instance.console_launch` when a link is opened or a reconnect is refused, and `integration.instance.console_open` when the console connects. Refusals keep the key's own reason, while the customer only sees a plain sentence. Each record names the organization that owns the cluster. Tokens are never recorded |
| **Inventory > Sessions** | The session appears as "<customer> via <key name>", and its details show the customer, the customer ID and the key |

Session audit rows carry the key's ID and its name at the time, and the subject, in their own columns (`api_key_id`, `api_key_name`, `subject_external_id`, `subject_email`), added by database migrations 049 and 050. The history keeps reading "<customer> via <key name>" after the key is renamed or deleted.

Every console and terminal session record, from a link or from a signed-in person, also says why it ended (`end_reason`, database migration 052). For example `access_revoked:access_ended` when the key lost access, `access_revoked:instance_replaced` when the instance was deleted or replaced, `session_ended` when the time ran out, `terminated` when an operator ended it, and `client_closed` when the customer closed the tab. Inventory > Sessions shows it in the session's details. Sessions recorded before the upgrade have no reason.

While a link's session is open, the customer's ID and email are kept encrypted with the dashboard's data key, both in the link's own records and in the live session list.

## Why there is no approval step per key

A signed-in administrator who opens a console in another organization's instance goes through break-glass. A console link does not, by design. The integration is opening its own customers' instances, unattended, every time a customer clicks, so a per-use approval would stop it working. The key is narrowed instead: `console.open` is never granted implicitly, the grant must name the cluster with `write` and the projects, retention and the shared `default` rule still apply, every session is recorded with the key and the customer, and revoking the key closes every open console within a minute. An organization that wants no integration consoles does not grant `console.open`.
