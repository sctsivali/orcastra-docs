# Image Export for Off-Site Copies

**An integration key that holds `image.export` can download one private image from a cluster, so another system can keep a copy of an instance outside it. The SHA-256 of the download equals the image's fingerprint, so the copy can be checked.**

OrcaHub uses it for off-site archives: it publishes a stopped instance as a private image, downloads the image here and deletes it from the cluster.

## Availability

CMP 1.1.0 and later.

---

## Set up the key

In **Settings > Integrations**, create an API key, tick **`image.export`**, and grant it the cluster with `write` and only the projects whose images it may take. An image published from an instance is that instance's whole disk, so no key gets this capability by default, and a key made before 1.1.0 does not have it.

## Download an image

```bash
curl -fsS -o image.tar.gz \
  -H "X-API-Key-ID: $ORCASTRA_KEY_ID" -H "X-API-Key-Secret: $ORCASTRA_KEY_SECRET" \
  "$ORCASTRA_API_URL/api/v1/integrations/image-exports/<fingerprint>?cluster_id=<cluster>&project=<project>"
sha256sum image.tar.gz   # equals <fingerprint>
```

Always compare the checksum. A download can end early when the key is revoked or the cluster drops the connection, and a short file does not match.

To continue a broken download, send `Range: bytes=<size so far>-`. The answer is 206 with the rest. It is 200 with the whole image when the cluster cannot start part-way, so check the status before you append.

Only images stored as one file can be exported. Instances published on LXD and Incus are.

## Answers

| Status | `code` | What to do |
|---|---|---|
| 404 | `image_not_found` | The project has no image with that fingerprint. |
| 409 | `split_image` | The image is stored as two files. Publish it again as one. |
| 413 | `image_too_large` | The image is larger than `IMAGE_EXPORT_MAX_BYTES`. |
| 416 | `range_not_supported`, `range_past_end` | Ask for the whole image, or for a byte inside it. |
| 429 | `key_busy` | This key already downloads its share. Wait for `Retry-After`. |
| 429 | `rate_limited` | The key started its hourly number of downloads. |
| 503 | `busy` | The server already streams its share. Wait for `Retry-After`. |
| 503 | `budget_unavailable` | Redis does not answer, so no download starts. |

## Limits

| Setting | Default | Meaning |
|---|---|---|
| `IMAGE_EXPORT_MAX_ACTIVE_PER_KEY` | 1 | Downloads one key may run at once |
| `IMAGE_EXPORT_MAX_ACTIVE_PER_WORKER` | 1 | Downloads one backend worker streams at once |
| `IMAGE_EXPORT_STARTS_PER_KEY_PER_HOUR` | 60 | Downloads one key may start in an hour |
| `IMAGE_EXPORT_MAX_BYTES` | 200 GiB | Largest image |
| `IMAGE_EXPORT_READ_TIMEOUT_SECONDS` | 300 | Longest the cluster may stay silent |
| `IMAGE_EXPORT_SEND_TIMEOUT_SECONDS` | 120 | Longest the caller may take to accept one 1 MiB piece |

Revoking the key, or taking the capability or the cluster from it, stops a running download within about 30 seconds. Every download is in the activity log with its size and how it ended.
