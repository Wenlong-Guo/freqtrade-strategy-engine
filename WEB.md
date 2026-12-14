# Read-only FSE web viewer

FSE Web serves a static same-origin viewer and JSON snapshots. It has no FSE database connection and exposes no mutation routes. Export on a machine that can read the FSE store; copy the published snapshot to the web host using the deployment's approved file transfer.

## Export a snapshot

```console
fse --project /path/to/fse-project web export --directory /srv/fse-view
fse web status --directory /srv/fse-view
```

`web export` writes `jobs/<job-id>.json` files first, then atomically replaces `overview.json` as the publication marker. A failed export leaves the previous overview readable. JSON output is limited to 256 MiB per file. Export fields are selected from public FSE records; raw strategy files, execution logs, frozen configuration, and credentials are not copied. Fields that the public store does not provide are omitted or left as empty detail arrays. A private data publisher may write the same public schema when richer analysis is available.

## Serve over TLS

The service requires a password file, certificate, and private key. The password file contains exactly one nonempty line (optionally terminated with CR/LF) and must be mounted read-only. The default username is `viewer`; credentials are checked with constant-time comparisons. Bind to loopback unless remote access is needed. Remote binding requires one or more explicit client IP/CIDR allowlist entries; unrestricted `/0` networks are rejected.

```console
fse web serve --directory /srv/fse-view \
  --host 192.0.2.10 --port 8787 --username viewer \
  --password-file /run/secrets/fse-web-password \
  --certfile /run/secrets/fse-web-cert --keyfile /run/secrets/fse-web-key \
  --allow-network 192.0.2.0/24
```

Only `GET` is accepted. `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, and `OPTIONS` return 405. Access is restricted to loopback clients and configured networks, and unauthenticated requests receive 401 before snapshot reads. Static routes are allowlisted; API file reads reject symlinks and files larger than 256 MiB. TLS is mandatory. The server adds `no-store`, `nosniff`, a restrictive same-origin Content Security Policy, and a no-referrer policy.

## Docker

The image is standard-library-only at runtime and runs as UID/GID 10001. It does not install packages, connect to FSE storage, or mount a Docker socket. The default image is `python:3.12-slim`; offline environments can pass a locally available image:

```console
docker build --build-arg PYTHON_IMAGE=python:3.12.16-slim -t fse-web:0.4.0 .
```

The entrypoint is `python -m fse.cli`. The default command is equivalent to:

```console
python -m fse.cli web serve --directory /data --host 0.0.0.0 --port 8787 \
  --username viewer --password-file /run/secrets/fse-web-password \
  --certfile /run/secrets/fse-web-cert --keyfile /run/secrets/fse-web-key
```

Because a wildcard bind requires an explicit allowlist, deployments must append `--allow-network <trusted-CIDR>` by overriding the image command. Mount the snapshot read-only at `/data`, and mount the password, certificate, and key read-only at the paths above. Ensure UID/GID 10001 can read the mounted files. Publish only the intended LAN port; the image itself does not configure a host firewall or network policy.

## Read schema

- `GET /api/overview` returns `{schema_version: 1, generated_at, tasks, jobs, events}` and may include `snapshot` consistency metadata plus `export_complete`/`pending_jobs` during bounded exports.
- `GET /api/jobs/<job-id>` reads `jobs/<job-id>.json`.
- `/`, `/index.html`, `/app.js`, `/style.css`, and `/icon.svg` are the only static routes.

Overview job percentage keys ending in `_pct` use percentage points (for example, `12.5` means 12.5%). `fee` is a string. Dates are ISO 8601 UTC strings. `baseline` and `parent` are separate fields; a baseline is never inferred to be the candidate's parent. Each job summary/detail pair may carry a matching `job_revision`; `snapshot_id` identifies the content set without changing when only `generated_at` changes. Missing values are normal; consumers should display them as unknown. Task snapshots may expose the loop's phase, next action, pause reason, deadline, and numeric `budget_remaining`. Job records may include semantic research stages (`training`, `study`, `acceptance`, `search`, `extension`) and a `metrics_basis` label. Detail documents may include `hypothesis`, `analysis`, `parameters`, `metrics`, `trade_rows`, `equity`, `epochs`, validation receipts, and `events`. Optional `policy` data can describe the baseline, policy version, hypothesis queue, reviews, search summaries, stability, and usage; absent policy fields, including AI usage, remain unknown. `snapshot.consistent` reports whether the event stream stayed unchanged during export; it is not a transaction guarantee. The generic exporter fills fields it can source from FSE's public store and uses empty arrays where FSE has no corresponding records. A richer publisher should atomically write each per-job file before atomically replacing `overview.json`.

The UI refresh behavior and detail rendering belong to the static viewer. FSE Web does not query a database or trigger research work on page load or refresh.

### Optional `policy.stability.assurance` Snapshot

A publisher may include `policy.stability.assurance` to report continuity acceptance evidence. The object has `schema_version: 1`, `status` (`pending`, `failed`, `passed`, or `insufficient`), string `release`, Unix-seconds `observed_at`, short field-name strings in `missing`, and `coverage`, a map from metric names to `{verified, required}` nonnegative integers. It may also include `interventions` (metric names mapped to nonnegative counts), nonnegative integer `offline_handoffs`, `recoveries` (a list of `{at, kind, outcome, request}`), and `usage` (categories mapped to `{input_tokens, cached_input_tokens, output_tokens, calls}`, each a nonnegative integer).

The publisher owns the required metrics, identities, freshness checks and observation window. Set `stale` explicitly. A verified autonomous run requires `passed`, a nonempty release, a valid timestamp, `stale: false`, a current parent report, empty `missing`, and nonempty coverage with every positive target met. It also requires at least one offline handoff, a nonempty map of zero intervention counts, a recovery list (possibly empty), and a nonempty usage map with cached input bounded by total input. Validation checks all entries before limiting the displayed rows.

Older snapshots keep their individual stability and usage sections. Missing assurance evidence is labeled unpublished. The viewer withholds a pass when disconnected, when snapshot time differs by more than 90 seconds, or when the snapshot is marked inconsistent, stale or incomplete. The viewer escapes displayed strings and limits recovery history to the latest 32 entries. This read-only view grants no authority to dispatch or release work.

The generic exporter projects an active wait without exporting raw requests. The host publisher supplies the separate assurance report under a task's policy or under a project policy bound to that task. The latter can coexist with exported task-local discovery. A task-local stability report takes precedence.

### Optional policy.discovery Snapshot

The Web snapshot may contain policy.discovery with schema version 1, string task, ISO 8601 updated_at, string state, string reason, and nullable ISO 8601 next_check_at. Supported states are computing, researching, discovering, supplementing, ready, waiting_evidence, blocked, failed, and paused. Optional counts and targets contain integer ideas, hypotheses, and ready. Optional history contains integer indexed, blocked, and unresolved. Additional optional sections are topics, sources, events, usage, and acceptance. Display only bounded, escaped, sanitized text. Source URLs require public HTTPS destinations and must never trigger automatic requests. Missing fields and missing discovery objects remain valid.
