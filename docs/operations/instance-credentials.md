# App Credentials for Billing Integrations

**An integration key that holds `instance.credentials` can read the first-login credentials an app wrote inside an instance, so a billing module can show them to the customer who bought the app. The key names a credential source by id. An Administrator decides which guest files and which keys exist as sources, so a key never reads a path of its own choosing.**

This is meant for a billing or client-area module (WHMCS, for example) that sells app instances such as WordPress, a database or a control panel, where the app generates its admin password on first boot and writes it to a known file.

## Availability

CMP 1.1.0 and later, and Orcastra Mini 1.1.0 and later.

---

## What the operator sets up

1. **Credential sources.** In **Settings > Integrations > App Credentials** (Administrators only), add one source per app:

    | Field | Meaning |
    |---|---|
    | Id | What an integration sends, for example `wordpress`. Lowercase letters, digits, `.`, `_` and `-`, up to 63 characters. It cannot change after the source is saved |
    | Label | A name for people |
    | Path | The file inside the guest, as an absolute path such as `/root/.app-credentials.env`. It must already be in its plain form (no `..`, `//` or trailing `/`) and cannot be under `/proc`, `/sys` or `/dev` |
    | Format | `env` (`KEY=value` lines), `json` (an object) or `ini` (sections) |
    | Keys | 1 to 20 keys to return. For `env` a variable name such as `ADMIN_PASSWORD`; for `json` a dotted path such as `admin.password`; for `ini` `section.key`, or `key` for a key outside any section |
    | Enabled | A disabled source answers as if it did not exist |

    Point a source only at a regular file the app writes. LXD and Incus containers, and LXD virtual machines, refuse a named pipe, socket or device; an Incus virtual machine's agent reports a device as a regular file, so a source pointed at one would be read within the size and time limits, and it waits on a named pipe until the time limit.

    A deployment holds at most 50 sources. Every key that holds `instance.credentials` can list the enabled sources' id, label, format and keys (never the path), so keep customer names out of labels. **Test on an Instance** reads the file from an instance you pick and says whether every key is there. It shows the key names it found and missed, never a value.

2. **A key for the integration.** In **Settings > Integrations**, create an API key, tick **`instance.credentials`**, and grant it the cluster with `write` and only the projects whose instances the integration may read. `write` is required because handing out a secret is more than reading inventory. No application type gets `instance.credentials` by default, and a key created before capabilities existed (legacy) never holds it.

3. **Optional limits** in the backend environment:

    | Setting | Default | Range | Meaning |
    |---|---|---|---|
    | `INTEGRATION_CREDENTIALS_READS_PER_KEY_PER_MINUTE` | 60 | 1 to 600 | Reads one key may make in a minute, across all instances |
    | `INTEGRATION_CREDENTIALS_READS_PER_INSTANCE_PER_MINUTE` | 12 | 1 to 120 | Reads one key may make of one instance in a minute. The default allows a poll every five seconds |

An add-on installation can ask for `instance.credentials` too. Like the other capabilities that reach inside a guest, the organization must have turned guest access on first. See [capabilities](../extensions/capabilities.md).

## Reading credentials

From the integration's server, with the key's two headers:

```bash
curl -sS -X POST "$ORCASTRA_API_URL/api/v1/integrations/instance-credentials" \
  -H "X-API-Key-ID: <YOUR_KEY_ID>" \
  -H "X-API-Key-Secret: <YOUR_KEY_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{
        "cluster_id": "<CLUSTER_ID>",
        "project": "<PROJECT>",
        "instance": "<INSTANCE>",
        "source_id": "wordpress"
      }'
```

`project` defaults to `default`. The body takes these four fields and nothing else: a `path` or any other field is refused with `422`.

When every key is in the file, the answer is `200`:

```json
{
  "ready": true,
  "source_id": "wordpress",
  "cluster_id": "<CLUSTER_ID>",
  "project": "<PROJECT>",
  "instance": "<INSTANCE>",
  "fields": {
    "ADMIN_USER": "admin",
    "ADMIN_PASSWORD": "<the value the app wrote>"
  }
}
```

Only the source's keys come back, whatever else the file holds. Treat the answer as a secret: hand it to the customer and do not log it.

### Not ready yet

An app writes its credentials some time after the instance starts. Until then the answer is `409` with `Retry-After: 10`:

```json
{
  "ready": false,
  "reason": "keys_missing",
  "message": "The credentials file does not hold every key yet. Ask again shortly.",
  "missing_keys": ["ADMIN_PASSWORD"],
  "retry_after": 10
}
```

| `reason` | Meaning |
|---|---|
| `file_missing` | The file does not exist yet |
| `file_incomplete` | The file is still being written (for example, JSON that does not parse yet) |
| `keys_missing` | The file exists but some keys are not in it yet; `missing_keys` names them |
| `instance_not_running` | The instance is stopped |
| `guest_agent_unavailable` | A virtual machine is still starting its agent |

Poll after `retry_after` seconds. Stop after a few minutes and tell the customer to try again later, rather than polling for ever.

### Refusals

| Status | When |
|---|---|
| `401` | The key ID or secret is wrong, or the key is revoked, inactive or expired |
| `403` | The key does not hold `instance.credentials` (the message names it), the grant does not cover the cluster with `write` or the project, the project is `default` on a cluster shared with another organization and a partner created the key, or the paid term is in retention |
| `404` | `source_not_found` (no such source, or it is disabled), `instance_not_found`, or the grant to that cluster is paused |
| `422` | A field is malformed or unknown, or `source_unreadable`: the file cannot be read as configured. Its `reason` says why: `symlink`, `not_a_file`, `too_large` (over 64 KiB), `binary`, `not_utf8`, `not_object`, `too_deep`, `not_json_number`, `value_too_long` (over 4096 characters), `value_not_printable` or `value_not_text` |
| `429` | `rate_limited`: over the per-key or per-instance budget. Honour `Retry-After` |
| `502` | `guest_read_failed`: the guest refused the read. Do not retry |
| `503` | `cluster_unreachable`, `budget_unavailable` (the budget cannot be counted right now, so reads are refused for safety), `busy` (too many reads are running, `Retry-After: 5`), or `guest_cooling_down` (see below). The body's `detail.code` says which. Honour `Retry-After` |
| `504` | `guest_timeout`: the guest did not start answering within 10 seconds, or did not send the whole file within 15. That instance then rests for two minutes on every backend worker, during which reads of it answer `503 guest_cooling_down` with the seconds left in `Retry-After`. Other instances on the same cluster are not affected |

Every answer carries `Cache-Control: no-store`.

### Which sources exist

```bash
curl -sS "$ORCASTRA_API_URL/api/v1/integrations/instance-credentials/sources" \
  -H "X-API-Key-ID: <YOUR_KEY_ID>" \
  -H "X-API-Key-Secret: <YOUR_KEY_SECRET>"
```

It lists the enabled sources with their id, label, format and keys, so an integration can offer them in its own settings. Paths are not shown. It needs `instance.credentials` too.

## How the file is read

- Through the cluster's file API, never by running a command in the guest, so it works on minimal images that have no shell.
- Only a regular file. A symbolic link, a directory, a named pipe, a socket or a device is refused (`not_a_file` or `symlink`), so a source cannot be pointed at another file through a link inside the guest. On an Incus virtual machine a named pipe answers `504 guest_timeout` instead, and a device is read as a file (see the note on sources above).
- At most 64 KiB, within 15 seconds.
- The same on LXD and Incus, for containers and virtual machines. A virtual machine needs its guest agent running; until it is, the answer is `409 guest_agent_unavailable`.
- Each backend worker runs at most 8 reads at once, 2 per cluster, so with the default four workers a cluster sees at most 8 at a time. A read past that answers `503 busy`.
- `env`: `KEY=value` lines, an optional `export`, comments, single or double quotes. Nothing is expanded, so `$HOME` stays `$HOME`.
- `json`: the top level must be an object; a key names a string, number or boolean by its dotted path.
- `ini`: no interpolation, so `%(name)s` stays as written.
- Text must be UTF-8. A value holding control or formatting characters is refused rather than passed on.
- An empty value, or `null` in JSON, counts as a key not written yet.

## Audit

| Where | What is recorded |
|---|---|
| Activity log | `integration.instance.credentials_read` for every read that returned credentials (with the key names), every refusal, and every read refused by a budget. Not-ready answers are not recorded, because an integration polls them. Each record names the organization that owns the cluster, so it shows in that organization's Cluster Log |
| Activity log | `deployment.credential_source.create`, `update`, `delete` and `test` for changes to the sources and each Test |

No record, log line or error body ever holds a value.
