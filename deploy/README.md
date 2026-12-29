# NomoSmart deployment operations

Current source uses authentication contract2. Start with [English README](../README.md), [繁中README](../README.zh-TW.md), and the [authentication guide](../docs/AUTHENTICATION.en.md). There is no bundled or optional identity-provider component in Compose/Helm. The directory and optional external OIDC service remain operator-managed.

This is an operating guide.

## Docker Compose

Compose needs Docker Engine 25 or later (health checks use `start_interval`). Put every setting you change in the operator file below; values exported only in your shell are not passed to the backend.

Prepare the operator `deploy/docker/nomosmart.env` from the [public example](docker/nomosmart.env.example), referenced platform Secret files, trusted edge/datastore TLS, a real directory Bind password and the [bootstrap configuration](docker/auth-bootstrap.example.json). The JSON contains configuration plus `admin_group_id`, not passwords. The group must exist in the real directory and contain the intended first administrator.

The package tool can generate platform Secret/TLS inputs; inspect `./deploy/package/nomosmart-package init --help` for the target/profile first. In a signed version package it verifies the package before writing anything and needs the independently trusted signer fingerprint through `--trusted-release-fingerprint` or `NOMOSMART_TRUSTED_FINGERPRINT` (the argument wins); `./nomosmart up` takes the same input for a fresh install. Existing generations are not automatically overwritten or rotated. Operator directory/OIDC credentials must match real external accounts, not a newly generated substitute. Protect credential files as regular owner-only files. An empty public previous-keyring example contains no keys; real previous keys require a private file.

For reviewed current source or explicitly compatible reviewed images:

```sh
docker compose --env-file deploy/docker/nomosmart.env config --quiet
docker compose --env-file deploy/docker/nomosmart.env build frontend backend
docker compose --env-file deploy/docker/nomosmart.env up -d
docker compose --env-file deploy/docker/nomosmart.env ps
```

Complete migration/bootstrap first. Sign in through the configured LDAP/OIDC mode as a synchronized normal administrator; OIDC administrators must also complete fresh authentication in system settings. Then:

```sh
docker compose --env-file deploy/docker/nomosmart.env run --rm --no-deps deployment-finalize
```

After success, change `DEPLOYMENT_PHASE=operational` in the operator file and recreate Backend, Worker, Beat, Frontend and edge with the same configuration. Verify `/api/backend/ready` through trusted HTTPS. A completed setup Job alone does not prove normal sign-in, authorization or a business workflow. There is no fixed initial application password.

For an existing bound installation, `./nomosmart status --json`, `logs` and `down` retain the host workflow's ownership/configuration checks. Its `up` command requires prepared real directory inputs; do not use it as a replacement for configuring the enterprise identity source. `down` preserves data volumes.

## Helm installation

If a local platform has unreliable DNS, optional `podHostAliases` can provide operator-managed IP/hostname mappings for this deployment's Pods. It defaults to an empty list and does not change cluster DNS. Keep database URLs and TLS hostname verification unchanged, and update mappings when Service IPs change. Test-only addresses must not be copied into production values.

Helm merges nested label maps when applying values. When selecting a custom ingress proxy, explicitly override every retained default selector key (including `app.kubernetes.io/name`) to match that proxy, or deliberately remove an unused key while retaining restrictive selectors. Check the rendered NetworkPolicy against the actual proxy labels; adding a new selector key does not replace the default labels.

### Ingress controller or Gateway API

Choose how traffic reaches the application:

| Setting | Use it when | What the chart configures |
| --- | --- | --- |
| `ingress.profile: ingress-nginx` (default) | Your cluster runs ingress-nginx, or a controller that reads its annotations | Three Ingress objects with the HTTPS redirect, the onboarding allowlist, the document upload body size, and the Public API without buffering plus its read timeout |
| `ingress.profile: generic` | Any other Ingress controller | The same three Ingress objects with only your `ingress.annotations` and `ingress.className` |
| `gatewayApi.enabled: true` | Your cluster runs a Gateway API implementation (`gateway.networking.k8s.io/v1`) | HTTPRoutes attached to `gatewayApi.parentRefs`; the Public API rule carries its read timeout |

With `generic` or Gateway API, configure these on your controller or Gateway:

- **HTTPS:** TLS on the listener or entry point, and the HTTP-to-HTTPS redirect on the controller. For Gateway API, `gatewayApi.httpsRedirectParentRefs` adds a 301 redirect route for plain-HTTP listeners.
- **Request size:** allow document uploads up to `ingress.documentUpload.requestMaxSizeMiB` (default: Backend file limit + 1 MiB) on `/api/backend/projects`. Frontend and Backend also enforce this limit themselves.
- **Streaming and timeout:** do not buffer or retry responses on `/api/public/v1`, and allow `ingress.publicApi.readTimeoutSeconds` (default 600) for a response. The Public API route carries `timeouts.request`, but not every Gateway API implementation applies it (Traefik v3.7 accepts and ignores it); set the timeout on the Gateway in that case.
- **Onboarding allowlist:** while `bootstrap.deploymentPhase` is `onboarding` or `factory_acceptance`, allow only `bootstrap.onboardingAdminAllowCidr`. The chart refuses to render these entries in those phases until you set `bootstrap.onboardingAllowlistEnforcedBy: controller`.
- **NetworkPolicy:** set `networkPolicy.ingressController` to the labels of your controller's or Gateway's proxy Pods.

Controllers that read ingress-nginx annotations may honor only some of them. For example, Traefik v3.7's ingress-nginx provider applies the allowlist and the HTTPS redirect but not `proxy-body-size`. Check each item above on the controller you use.

Gateway API routes use the hosts and paths in `ingress.hosts` (every host needs the same paths; `pathType` `Prefix` or `Exact`), or `gatewayApi.hostnames` when set. To move an existing installation, enable `gatewayApi` next to the Ingress objects, check traffic through the Gateway, then set `ingress.enabled: false`. Production values need either an Ingress with TLS or Gateway API routes.


| Path | Supported input and lifecycle |
| --- | --- |
| Protocol installer | `external-services`, existing runtime Secret, explicit owned namespace/context; plan → install/resume → normal sign-in → finalize → verify |
| Direct chart | Reviewed bundled or external-services values; operator performs the same bootstrap/onboarding/finalization stages |
| Current one-click | `--protocol-config`, external-services only; private initialization → read-only plan → bound confirmation → normal sign-in checkpoint |
| Legacy factory/contract1 | Archived source; excluded from current protocol packages and current installation entry points |

For the protocol installer, copy the [target TOML](installer/nomosmart-install.protocol.example.toml) and [values JSON](installer/protocol-values.example.json) to a private operator directory. Replace all example endpoints, CA/Secret names, image references, source/group identifiers, application origin and target fields. Use an absolute chart path or a correct path relative to the target TOML. Set endpoint allowlists to the real directory and chosen OIDC hosts; never disable TLS verification.

The target example names `protocol-values.json`. Save the copied JSON under that name in the operator directory, or adjust `values_file` explicitly.

The runtime Secret supplies platform/database/migration/storage credentials and encryption keys. Bootstrap additionally needs `DIRECTORY_BIND_PASSWORD` and, for an OIDC client that requires one, `OIDC_CLIENT_SECRET`. Keep `secrets.data={}` and use `secrets.existingSecret`. Authentication CA Secret keys must match `ca_reference` filenames in bootstrap configuration. Persist the encryption keys required by existing database ciphertext.

Create only the intended namespace. If the operator precreates it to provision Secrets, label that **new** namespace with `nomosmart.io/protocol-installation` equal to the target `installation_id`. A namespace owned by another installation must not be relabeled or reused. The installer will reject mismatched ownership.

```sh
./deploy/installer/nomosmart-install plan --protocol-config /operator/path/target.toml
./deploy/installer/nomosmart-install install --protocol-config /operator/path/target.toml
# Complete synchronized normal-administrator sign-in in the browser first.
./deploy/installer/nomosmart-install finalize --protocol-config /operator/path/target.toml
./deploy/installer/nomosmart-install verify --protocol-config /operator/path/target.toml
```

`/operator/path` is a placeholder. `install`/`resume` may return exit10 with `action-required`; this is the normal sign-in checkpoint, not completed onboarding. After interruption inspect `status` before another mutating command. The installer does not administer an IdP or create a directory user.

For a **direct bundled chart** deployment, begin with [values-bundled.example.yaml](helm/nomosmart/values-bundled.example.yaml) and complete bundled operator values including runtime/TLS Secrets, authentication bootstrap, images, storage and ingress. Do not reuse the external-services JSON unchanged. Inspect the real rendering first:

```sh
helm lint deploy/helm/nomosmart
helm template "$NOMOSMART_RELEASE" deploy/helm/nomosmart \
  --namespace "$NOMOSMART_NAMESPACE" \
  -f deploy/helm/nomosmart/values-bundled.example.yaml \
  -f "$NOMOSMART_HELM_VALUES" --set installer.deploymentStage=application
```

Rendered manifests can contain Secret data; keep output private and do not paste it into logs/chat. Apply only to the explicit reviewed context/namespace. Initial application-stage values use `bootstrap.deploymentPhase=onboarding`. After normal administrator sign-in, apply the same complete values with `bootstrap.finalize.enabled=true`; after that Job succeeds, set it false and change both `installer.deploymentStage` and `bootstrap.deploymentPhase` to `operational`. Wait for real Jobs and readiness at each stage. The protocol installer automates these stages for its external-services path.

Across the contract2 upgrade, remove retired `keycloak.*`, `global.keycloakPath`, `bootstrap.keycloak*`, product-specific env/Secret/PostgreSQL fields and identity routes. Supply complete explicit values with `--reset-values`; do not carry old values across with `--reuse-values`. An actual upgrade removes old release-owned identity workloads/routes/product Secrets, so arrange independent IdP/data/credential custody first. Published SQL and historical identity fields remain; these scripts do not DROP old databases or clear retained PVCs.

## Configuration and secrets

### Document upload transport limit

The existing Backend setting `NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB` is the
per-file authority (legacy `MAX_UPLOAD_SIZE_MB` fallback, default 45 MiB, which
matches the native PDF OCR input limit; 100 MiB before CHG-586). It is the
ceiling: the per-file limit users get is the system parameter
`max_upload_size_mb` on the settings page, which defaults to 20 MB and can be
raised up to this value without redeploying. An installation whose administrator
set that parameter above 45 keeps the matching deployment value.
The edge must also allow multipart framing: its finite whole-request default is
the effective file limit **plus 1 MiB**, so 45 MiB files use a 46 MiB envelope.

`NOMOSMART_DOCUMENT_MAX_TEXT_TOKENS` (default 290000, 1000..10000000) caps the
text one document may carry, counted in product tokens (one Chinese character is
one token; English is about 7 bytes a token). It is checked when station 1 ends
and when the full text is saved; a larger document stops with
`document_text_too_large` and should be split. Raising it needs more worker
memory (table above) and a Tagging model with a matching context window.
All units here are 1024² bytes. The extra space does not increase the file limit.
Multiple files keep their existing single multipart request and per-file results;
the entire batch including framing must fit the request envelope. An oversized
request receives edge HTTP 413 before Backend; split it into smaller batches.
This does not promise unlimited batches or change automatic-extraction rules.

Helm optional `ingress.documentUpload.requestMaxSizeMiB` overrides the request
limit; leave it omitted to derive from Backend, including compatible prior values.
The integer must be at least the file limit plus 1 and at most 10241. Explicit
null, empty, zero, non-integer and conflicting path/annotation values fail closed.
The separate `*-document-upload` Ingress sends `/api/backend/projects` to the
same Frontend proxy, preserving host, TLS, class and source/security annotations.
It covers uploads and version updates without exposing Backend directly. Root,
other application and public API limits are not raised, and other application
Ingress resources retain their paths and limits.

Compose uses the same exact/slash-prefix path. Its mounted executable
`16-document-upload-config.sh` derives a numeric nginx include before template
expansion; it does not rely on exports from a child script. Optional
`DOCUMENT_UPLOAD_REQUEST_MAX_SIZE_MB` belongs in the configured runtime `env_file`
(not a blank placeholder); omission derives the limit. The per-file settings in
the edge environment mirror the Backend Compose environment. Changing deployment
configuration requires applying it to the edge/workloads, not rebuilding images.
Keep this script executable and `/etc/nginx/includes` writable at startup.

Verify the actual generated nginx location limits and inherited allowlists,
then prove transport/auth rejection and real authorized upload separately.
A Backend 401 proves transport to authorization, not successful file ingestion.
The Frontend forwards bounded chunks and the Backend uses bounded disk scratch
space. Watch memory, disk capacity, and restarts during boundary checks;
do not increase memory limits or remove the cap just to make validation pass.

### Database and worker limits

All values below are optional; the defaults keep the PostgreSQL and Celery
behavior unchanged from earlier versions. Set them in `deploy/docker/nomosmart.env` or Helm `backend.env`.

| Setting | Default | Recommended production value |
| --- | --- | --- |
| `NOMOSMART_DB_POOL_SIZE` / `NOMOSMART_DB_MAX_OVERFLOW` | 10 / 20 | Keep unless PostgreSQL `max_connections` requires less |
| `NOMOSMART_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS` | 0 (no limit) | `3900000` (65 min). Must exceed the longest upload. Questions return their database connection before every model call, so the Chat Model timeout no longer counts |
| `NOMOSMART_API_THREADS` | 40 | Threads one backend process runs requests on (1–1000). A question waits for its model on one thread, so questions answered at once are about backend processes × this value (Compose: `BACKEND_WORKERS` per container; Helm: one process per Pod). See [Question capacity](#question-capacity) |
| `NOMOSMART_DB_STATEMENT_TIMEOUT_MS` | 0 (no limit) | `0`; report exports and graph reconciliation can run long single statements |
| `NOMOSMART_CELERY_SHORT_TASK_SOFT_TIME_LIMIT_SECONDS` | 300 | 300 for heartbeat, scheduling, outbox dispatch, notification and recovery tasks (hard limit +30 s) |
| `NOMOSMART_CELERY_LONG_TASK_SOFT_TIME_LIMIT_SECONDS` | 0 (no limit) | Set only after measuring the longest OCR, directory sync, validation and graph sync runs |
| `NOMOSMART_CELERY_VISIBILITY_TIMEOUT_SECONDS` | 3600 | Larger than the longest late-acknowledged task, or Redis redelivers it |
| `BACKEND_WORKERS` (Compose) | 2 | API processes in the backend container. Helm runs one process per Pod; scale Helm with replicas |
| `COMPOSE_LOG_MAX_SIZE` / `COMPOSE_LOG_MAX_FILES` (Compose) | 10m / 5 | Each container's log file size and how many rotated files are kept |
| `OPENSEARCH_INDEX_REPLICAS` | auto | `auto` uses 0 replicas on one OpenSearch data node and 1 on two or more; or set 0–9. Existing indexes are aligned within about 10 minutes |
| `OPENSEARCH_INDEX_SHARDS` | 1 | Primary shards of each new search index (1–1024). A shard cannot be resized once its index exists, so set this before upgrading to migration 083 or before importing at scale: aim for about 10–50 GB per shard and a multiple of the data-node count. See [Search index sizing](#search-index-sizing) |
| `FRONTEND_MEM_LIMIT` / `BACKEND_MEM_LIMIT` / `WORKER_MEM_LIMIT` / `BEAT_MEM_LIMIT` (Compose) | 320m / 1792m / 2240m / 320m | `BACKEND_MEM_LIMIT` covers every `BACKEND_WORKERS` process; raise it with more workers. `WORKER_MEM_LIMIT` (Helm `worker.resources`, 2240Mi) covers two documents processed at once, each up to a 45 MB PDF through OCR or about 290,000 tokens of text (about 2 MiB of English, the default `NOMOSMART_DOCUMENT_MAX_TEXT_TOKENS`); raise it with `CELERY_WORKER_CONCURRENCY` or a higher text limit |
| `NOMOSMART_PROVIDER_RETRY_MAX_ATTEMPTS` / `NOMOSMART_PROVIDER_RETRY_MAX_WAIT_SECONDS` | 0 / 30 | Retries after HTTP 429, 503 or 529 for Tagging (processing, content updates and the auto-tag buttons), Embedding builds and OCR (OCR also only while its document deadline allows the wait). Each wait follows `Retry-After` when the provider sends it (giving up at once when it asks for longer than the maximum), otherwise 1, 2, 4… seconds with jitter. A Tagging, OCR or Embedding model's own retry settings take precedence. Chat, streaming answers, Judge, reranking and query embeddings never retry. A 503 or 529 can mean the provider already handled the request, so a resend may be billed twice; OCR usage records how many such resends happened (`unconfirmed_retries`). If you set `NOMOSMART_CELERY_LONG_TASK_SOFT_TIME_LIMIT_SECONDS`, keep it above retries × maximum wait |
| `NOMOSMART_TAGGING_MAX_CONCURRENCY` | 1 | Tagging Model calls one document's auto-tag step sends at once (1–16). Calls at once across the deployment are worker replicas × `CELERY_WORKER_CONCURRENCY` (Helm `worker.concurrency`, default 2) × this value; for example 1 replica, 2 documents and 4 give up to 8. Raise it only within the Tagging Model provider's rate limit; a single-GPU local model may not get faster |

### Question capacity

A question uses a database connection only while it reads its scope and history and while it writes its record;
it returns the connection before each model call (follow-up rewrite, query embedding, classification, reranking,
answer). Two figures bound how many people can ask at once:

- **Threads**: questions answered at once ≈ backend processes × `NOMOSMART_API_THREADS`. For example 1,500
  people asking at once need about 38 processes at the default 40, or 8 at 200. More threads need more memory
  per process; raise `BACKEND_MEM_LIMIT` or the Pod resources with them, and keep the Chat Model provider's
  own concurrency limit in mind.
- **Database connections**: backend processes × (`NOMOSMART_DB_POOL_SIZE` + `NOMOSMART_DB_MAX_OVERFLOW`) plus
  the Worker and Beat must stay below PostgreSQL `max_connections` (100 by default). A connection pooler and
  PostgreSQL tuning for large deployments are planned separately.

A conversation answers one question at a time: a second request for the same conversation while one is in
progress returns `409 conversation_busy`. The conversation lock lives in Redis; if Redis cannot be reached, a
question returns `503 conversation_lock_unavailable` without calling a model.

The Worker writes its liveness file `nomosmart-worker-heartbeat` in a directory of its own, `/run/nomosmart-worker`
by default, and the Worker probes read it there. Compose mounts a 1 MiB tmpfs for it on the Worker; to use another
absolute path, set `NOMOSMART_WORKER_HEARTBEAT_DIR` in the shell or the Compose `.env` file (not in
`nomosmart.env`), so the mount and the setting change together. Helm mounts a memory `emptyDir` at
`worker.heartbeatDirectory` (same default) and points the Worker at its subdirectory `heartbeat`, which the Worker
creates with mode 0700, because Kubernetes creates the `emptyDir` itself root-owned with mode 0777.

Compose application services drop all Linux capabilities and set
`no-new-privileges`; the backend-image services keep only CHOWN, FOWNER, SETUID,
SETGID and DAC_OVERRIDE for the root entrypoint that copies secrets and then runs
the application as UID 10001 with no effective capabilities. In Helm, every
application Deployment and Job has a container `securityContext` and resources,
`frontend.readOnlyRootFilesystem: true` runs the frontend on a read-only root
filesystem with writable `emptyDir` for `.next/cache` and `/tmp`, and
`autoscaling.frontend|backend.enabled` adds an HPA with `replicaCount` as the
minimum. Pods already roll on every Helm upgrade through the release-revision
annotation. Pin images by digest with `tag: "<version>@sha256:<digest>"`.

### Search index sizing

From migration 083, search indexes use the scale layout: vectors are stored at half precision (faiss fp16, cosine
similarity) and left out of each document's stored source (a checksum stands in for them), and each Embedding Profile
has one published index and one shared staging index. After the upgrade the Worker rebuilds the existing indexes in
this layout from the vectors PostgreSQL keeps, about every 10 minutes until done (no model is called); search keeps
using the old indexes until each profile has been rebuilt and checked, then the old indexes are deleted. To start
the rebuild at once and wait for it, run `python -m app.deployment.rebuild_search_indexes` in the backend container.
OpenSearch needs room for a second copy of the indexes while it runs. Going back to the previous release after the
switch means restoring the PostgreSQL backup and the OpenSearch snapshot taken before the upgrade.

| Item | Guidance |
| --- | --- |
| Vector memory | About 1.1 × (2 × dimensions + 128) bytes per chunk per copy, outside the JVM heap; for 1,536 dimensions about 3.5 KB. 900 million chunks need about 3.2 TB per copy (one replica doubles it) |
| k-NN memory limit | `knn.memory.circuit_breaker.limit` (cluster setting, default 50%) is a share of the memory left after the heap. Example: 256 GB node, 31 GB heap, limit 90% → about 200 GB for vectors |
| Heap | At most half the node memory and at most 31 GB; vectors do not use the heap |
| Disk | Text, keyword fields and the vector index; about 7–9 KB per chunk per copy (estimate). 900 million chunks with one replica need about 13–16 TB plus room for one rebuild |
| Shards | `OPENSEARCH_INDEX_SHARDS`: about 10–50 GB per primary shard and a multiple of the data-node count; fixed once an index exists. Example: 900 million chunks ≈ 7 TB per copy → 140–700 shards; 160 on 16 data nodes |
| Topology | Production bundled OpenSearch runs three nodes (`values-opensearch-large.example.yaml` gives each a 31 GB heap and 64 GiB). Larger collections use an operator-managed cluster (`opensearch.mode: external`) with dedicated cluster-manager nodes |
| Bulk import | Keep `refresh_interval` enabled (never `-1`): publishing and staging wait for the next refresh before they report success. A longer interval (for example `30s`) during a large import is acceptable but delays each publish by up to that interval |

### Public API edge routing

The external contract is the Open Responses compatible `POST /api/public/v1/responses`
(JSON, or SSE with `stream: true`) and `POST /api/public/v1/responses/{response_id}/feedback`.
Multi-turn questions send `previous_response_id`; `CHAT_HISTORY_MAX_TURNS`
(default 5) and `CHAT_HISTORY_MAX_CHARACTERS` (default 12000) bound the earlier turns sent
to the model. CSV validation can group rows into multi-turn scenarios with `conversation_key`
and `turn`; `VALIDATION_SCENARIO_MAX_TURNS` (default 20) caps a scenario.

Question answering settings live in the database and are managed in System settings →
Question answering: reference routing and expansion, sub-question splitting
(`subquestion_enabled`, `subquestion_max`) and retrieval (`retrieval_top_k`,
`retrieval_top_p`, `retrieval_min_score`, `rerank_enabled`, `rerank_model_id`), plus a
per-project reranking switch. Reranking needs a separate `/rerank` service (Cohere or TEI
format, for example TEI with `BAAI/bge-reranker-v2-m3`) that you run and register as a
Reranker model; Compose, Helm and the installer do not include one, and an answer falls
back to normal ranking if the service fails. `python -m app.deployment.backfill_relations`
adds supersede relations to already extracted chunks and releases references that still
point at deleted documents (safe to repeat). Which migration introduced each setting, and
what to do when upgrading, is in [UPGRADING.md](../UPGRADING.md).
These are API-key endpoints, not the web UI's `/api/backend` OIDC proxy.

Compose's existing TLS edge forwards only `/api/public/v1/` to the internal HTTP
origin `BACKEND_EDGE_UPSTREAM` (default `http://backend:8000`). It must not contain
credentials, a path, query or fragment. The mounted `15-public-api-config.sh`
validates settings before nginx template expansion. Keep this script executable.
`PUBLIC_API_READ_TIMEOUT_SECONDS` defaults to `600`, integer `1..3600`; it only
sets the public proxy's idle-read timeout, not a Provider timeout. Existing edge
TLS, host bindings, body limits and onboarding source restrictions are unchanged.

The edge looks up the Backend and Frontend names again every 2 seconds, so it follows a
replaced container to its new address without a restart, and it starts even while one of
them is stopped. The DNS servers come from the edge container's own `/etc/resolv.conf`.
If you change `BACKEND_EDGE_UPSTREAM` or `FRONTEND_EDGE_UPSTREAM`:

- Use a Compose service name or a full DNS name. A short name that only works through a
  DNS search domain is not found.
- An IP address, or a name you add to the edge with `extra_hosts`, is read once when the
  edge starts. Recreate the edge after changing it.

A custom `EDGE_IMAGE` must be based on the official nginx image, version 1.27.3 or later.

Helm creates a separate `*-public-api` Ingress by default, sharing the main
Ingress hosts, TLS, class and effective source/security annotations (including
the onboarding allowlist). Public-only buffering and upstream retry are disabled.
Other application Ingress resources retain their paths and limits.
Backend NetworkPolicy retains Frontend access and adds only the configured
Ingress controller namespace AND pod selector on Backend's named `http` port.
It does not expose an internal API or open Backend to all Pods.

Optional `ingress.publicApi.enabled` (default `true`) and
`ingress.publicApi.readTimeoutSeconds` (default `600`, integer `1..3600`) have
template defaults even when omitted from compatible prior values.
Explicit null or invalid values fail schema checks. Disabling the public route
also omits its extra network rule. Conflicting public paths, rewrite/regex,
snippet or SSL-passthrough annotations are rejected instead of silently changing
the API or weakening inherited access controls. Review the new Ingress and exact
NetworkPolicy delta before any approved upgrade; editing defaults alone is not
evidence that the running release has changed.

Validate missing-key JSON `401 api_key_required` through the actual TLS edge,
then separately test authorized JSON/SSE, scope and revoked-key behavior.
Do not follow a failed/unknown POST by automatically retrying a billable query.
No source restriction is removed: a local allowlist still means local access,
not public Internet access. nginx ingress uses no proxy cache by default; do not
enable a controller-wide cache/custom template for these credentialed endpoints.

Frontend upload feedback accepts optional `FRONTEND_UPLOAD_WAIT_NOTICE_MS` (default
`30000`, integer `1000..300000`) through Compose or Helm `frontend.env`. It controls
only the slow-confirmation notice. It does not time out uploads, cancel server work,
change file-processing policy, or generate percentages. Omitted legacy settings
use the default; explicitly invalid values fail validation. Unknown progress is
animated without a percentage; confirmed Pipeline reports retain percentage bars.

Use `deploy/docker/nomosmart.env.example` as the **non-secret** Compose template.
Keep real runtime settings outside Git in an operator-owned config file and
provide the referenced Secret files with restrictive permissions. Do not print
resolved Compose config, Helm Secret manifests, tokens or private keys in logs.
Use the checked-in mounted-file contracts; do not bake credentials into images.

The default Compose profiles are
`postgresql,redis,rustfs,opensearch,neo4j`. A profile selects the bundled
service, not permission to replace an existing external datastore. To use an
external service, disable its profile and explicitly configure its endpoint,
credential files and TLS trust. Confirm readiness against the intended service.
Configure OIDC issuer/client/metadata in authentication bootstrap or unlocked Web settings,
with explicit allowlisted internal transport only when needed. Never disable verification to make a TLS failure pass.

For Helm, use `deploy/helm/nomosmart/values.yaml` plus an environment-specific
overlay and approved image tags/digests. Each peripheral supports `mode: bundled`
or `mode: external`; see `values-bundled.example.yaml` and
`values-external-services.example.yaml`. Non-sensitive values become ConfigMaps;
use existing/external Secret references for secrets. Check PVC/PV retention,
storage classes, issuer/TLS, Ingress allowlists and supporting-service ownership.

## Validation before writes

Backend readiness has an optional `backend.readinessTimeoutSeconds` integer
(1–60). Omitted keys, including compatible prior values, retain 5 seconds.
The Docker Desktop values overlay sets it to 10 seconds.
This only tolerates occasional readiness latency; it does not speed up requests,
change health results, or extend liveness (5 seconds), dependency or Ingress
timeouts. Explicit null, zero, wrong types and out-of-range values are rejected.

The probe calls `/api/v1/ready/serving`, which leaves out the Worker heartbeat and
Neo4j: without them sign-in, questions and imports still work, so the Pods stay in
service. While Neo4j is unavailable, graph views and publishing answer 503 within 15
seconds and work again once it is back. Monitor `/api/v1/ready` to notice a stopped
Worker or Neo4j; it keeps the full check.

Bundled OpenSearch probes have explicit, bounded budgets: Kubernetes timeout
10 seconds, curl connection timeout 2 seconds, total curl timeout 8 seconds and
readiness server wait 5 seconds. Configure `opensearch.probes.timeoutSeconds`
(1–60), `connectTimeoutSeconds` (1–30), `maxTimeSeconds` (1–60) and
`readinessWaitSeconds` (1–30). Require connection <= total < Kubernetes timeout
and server wait < total. Periods/failure counts, authenticated TLS and hostname
verification are unchanged. No retry-until-success or unlimited timeout is used.

The optional example in `values.yaml` is deliberately commented out: omitted
keys (including compatible prior values releases) use template defaults, while
explicit null, zero, wrong types and conflicting budgets are rejected rather
than lost during Helm's default coalescing. External OpenSearch has no bundled
probe or resource changes. The Docker Desktop overlay alone requests 2 GiB and
limits 4 GiB for OpenSearch; other profiles keep their memory defaults. CPU,
512 MiB Java heap, image, replica count and volumes are unchanged. Account for
the shared Docker VM's capacity, not the sum of kind nodes' reported memory.

Within an already compatible contract2 release, review only the necessary
probe/resource changes while supplying the complete approved configuration. Changing probes/resources rolls
the StatefulSet Pod; single-node search can be briefly unavailable. Retained
PVCs are not backups. A rollback can restore the previous smaller memory limit
and probe budget; verify actual health instead of assuming recovery.

Run from the repository root:

```sh
docker compose --env-file deploy/docker/nomosmart.env config --quiet
helm lint deploy/helm/nomosmart
```

After startup, verify health, readiness, identity synchronization, model
connections, and a basic document workflow as described in the installation
guide. Configuration rendering checks syntax; runtime verification checks the
installed services.

Render with the exact approved release/revision and values; use hidden-Secret
server-side dry runs when authorized, retaining a canonical digest and bounded
resource diff. A dry run does not permit Helm writes, Jobs or migrations.

## Startup and migration

### Compose Secret preparation

Compose alone selects `compose-secret-entrypoint.sh` with a fixed service
profile and a dedicated `/run/nomosmart` tmpfs. Its short root phase copies only
mounted, allowlisted ordinary Secret/TLS files; host files stay owner-only and
read-only. Private copies are service-owned `0400`; root-owned `0710` parents
permit only service-group traversal, not replacement of paths. The helper
rejects symlinks, unexpected destinations and legacy arbitrary-copy controls,
then runs the real command under the service UID/GID. PostgreSQL retains its
upstream initialization and `gosu` handling; its Compose `command: [postgres]`
is explicit because an entrypoint override clears the image's default CMD.
Do not invoke this Compose helper
from Helm or add global `NOMOSMART_RUN_AS` settings to shared images.

The shared Secret-export entrypoint performs no copy or privilege change, so
Migration can still start directly with Helm's UID 10001/security restrictions.
Backend/Worker/Beat retain their commands. Worker and Beat now directly await
successful migration/bootstrap and a healthy bundled Redis; they do not wait
for Backend health, which depends on actual Worker heartbeats. Migration target
checks remain required; an unset target is not a successful installation.

Fresh Compose packages generate distinct strong OpenSearch admin/service
passwords. Repeating `init` preserves an existing package byte-for-byte; this is
not automatic password rotation or a repair of an existing weak credential.
Other Helm profiles and operator-supplied credentials keep their prior contract.
Missing minikube does not require installing it for Compose; host/port and other
runtime checks remain in place.

### File-processing policy initialization (new installations)

A new database has no file-processing policy. Until it is initialized, every
upload and extraction is refused with `file_processing_policy_missing`, and
System management > Status shows `file_processing_policy` as degraded. The
policy is not created automatically and has no settings screen; an
administrator initializes it once with the maintenance command, using an
application session of a user who has System management view and edit
permissions. The session cookie goes through standard input only, never on the
command line.

1. Sign in to NomoSmart as that administrator and copy the value of the
   `__Host-nomosmart_session` cookie from the browser.
2. Pick a new deployment ID (any UUID, for example from `uuidgen`) and keep it
   with the deployment records.
3. Run the command in the backend workload.

Docker Compose:

```bash
read -rs "c?Session cookie: " && print && printf '{"session_cookie":"%s"}' "$c" | docker compose --env-file deploy/docker/nomosmart.env exec -T backend python -m app.deployment.file_processing_policy initialize --expected-revision 0 --deployment-id "$(uuidgen | tr A-Z a-z)"; unset c
```

Helm (release `nomosmart` in namespace `nomosmart`; the backend Deployment is
`<release>-backend`):

```bash
read -rs "c?Session cookie: " && print && printf '{"session_cookie":"%s"}' "$c" | kubectl -n nomosmart exec -i deploy/nomosmart-backend -- python -m app.deployment.file_processing_policy initialize --expected-revision 0 --deployment-id "$(uuidgen | tr A-Z a-z)"; unset c
```

The command prints the policy as JSON with `"revision": 1`. Use `read` instead
of `initialize` (same input, without the extra flags) to check it later. Refresh
System management > Status: `file_processing_policy` turns healthy and shows the
revision. An existing installation keeps its policy across upgrades; do not run
`initialize` again there.

### Recovering a stuck document execution

If a worker process disappears in the middle of a document (killed, out of
memory, container stopped), its execution stays `recovery_required` after the
heartbeat expires. While any execution is in that state, no new document is
admitted. Errors inside the worker no longer cause this: the worker marks the
document failed and finishes normally. For the remaining cases, an administrator
releases one execution at a time with the maintenance command, using the same
application session as policy initialization (System management view and edit,
cookie through standard input only).

1. Find the stuck execution ID (for example from the worker logs or
   `SELECT id FROM file_processing_executions WHERE state = 'recovery_required' AND kind = 'document' AND released_at IS NULL`).
2. Confirm the worker named by `worker_identity` in the preview is no longer
   running (its container restarted or the process is gone).
3. Preview, then commit with the returned `scope`:

```bash
read -rs "c?Session cookie: " && print && printf '{"session_cookie":"%s","execution_id":"%s"}' "$c" "<execution-id>" | docker compose --env-file deploy/docker/nomosmart.env exec -T backend python -m app.deployment.document_execution_recovery preview > /tmp/nms-recovery-preview.json; unset c
```

```bash
read -rs "c?Session cookie: " && print && jq -c --arg c "$c" --arg w "<worker_identity from preview>" '{session_cookie:$c, scope:.scope, confirmation:{worker_identity:$w, worker_stopped_confirmed:true}}' /tmp/nms-recovery-preview.json | docker compose --env-file deploy/docker/nomosmart.env exec -T backend python -m app.deployment.document_execution_recovery commit; unset c
```

For Helm, replace `docker compose ... exec -T backend` with
`kubectl -n nomosmart exec -i deploy/nomosmart-backend --`. A successful commit
prints `"status": "recovered_failed"`; repeating it prints `already_recovered`.
The document and its interrupted step become failed and new documents are
admitted again; users reprocess it with the normal retry. Every commit is audited
(`file_processing.document_execution.recovered` or `.recovery_rejected`).
Rejections such as a recent heartbeat, a different `worker_identity` or rows that
changed after the preview leave all data unchanged; preview again and retry.

### OpenAI models

OpenAI Chat and Judge models only use the Responses API. The model API rejects
`api_mode=chat_completions` and OpenAI endpoints ending in `/chat/completions`
with `openai_chat_completions_unsupported`. A model whose base URL points to a proxy
that only supports Chat Completions needs the vLLM or Custom provider. Models
migrated from Chat Completions record the previous mode in
`config.api_mode_migrated_from`; see [UPGRADING.md](../UPGRADING.md) for the
upgrade that switched them.

The connection test now sends one small real request after confirming that the
model exists: a 16-token Chat/Judge request, one short embedding, or an OCR
input-token count (no recognition). Chat, Judge and Embedding tests therefore
incur a small provider charge. OpenAI Chat and Judge requests without their own
`max_output_tokens` use `NOMOSMART_PROVIDER_OPENAI_DEFAULT_MAX_OUTPUT_TOKENS`
(default 8000); the test request cap is `NOMOSMART_PROVIDER_PROBE_MAX_OUTPUT_TOKENS`
(default 16).

### Migration contract

The source-bound [migration contract](migrations/release-contract.json) defines the
current SQL target: its version, file hash and Flyway checksum. For an empty database,
official Flyway applies the unchanged
[B054](../sql/migrations/B054__protocol_authentication_and_sessions.sql) baseline, then
every later `V0NN` migration up to that target. Existing databases retain their published
migration chain and continue forward to the target. Each migration file lists its rollback
SQL. No new baseline or rewritten historical SQL is introduced. Contracts of earlier SQL
targets remain readable for their original releases. What each migration changes, and
the target and checksum of every release, are in [UPGRADING.md](../UPGRADING.md).

The generated Compose and Helm configuration supplies `MIGRATION_REQUIRED_VERSION` and
`MIGRATION_REQUIRED_CHECKSUM` from the migration contract, and an empty
`MIGRATION_BASELINE_CHECKSUM`. Helm uses `migration.requiredVersion`,
`migration.requiredChecksum`, and `migration.baselineChecksum`. The current
contract validates the additive SQL target, rather than inventing a same-version
baseline. Flyway still validates the installed migration history. Keep the version
as a string. Flyway's signed32-bit checksum and the SQL file's SHA256 hash serve
different purposes. Preserve the values supplied with the release.

For source development, add these values to `backend/.env` as described in the
installation guide. Review all migration settings before reusing older values.
`MIGRATION_CHECK_TIMEOUT_SECONDS` / `migration.checkTimeoutSeconds` default to 10
(range 1–60); connection and statement waits are bounded, not an overall bootstrap
duration guarantee. Do not override chart-managed migration keys via backend or
frontend environment dictionaries.

Backend/Worker/Beat/bootstrap use the same read-only history check. Frontend init
compares the verified `deployment.database.detail` in Backend's existing readiness
JSON against its typed target contract (`migrated:<canonical version>:<checksum>`).
This adds no Frontend database credentials or network access. A healthy old Backend
without the matching verified detail is not sufficient. Missing/failed target,
wrong checksum or a newer unapproved schema blocks startup/readiness; no repair,
DDL or automatic target downgrade occurs in the checker.

These checks protect new application startup. Review Job ordering, old replica
availability, and rollback compatibility when planning an upgrade. The official
Flyway image is pinned in [external-dependencies.lock.json](release/external-dependencies.lock.json)
and consumes NomoSmart SQL through mounts or ConfigMaps.

For a separately approved, configured Compose environment, explicitly select the
same project name, file and operator configuration for every operation:

```sh
docker compose --env-file /operator/path/nomosmart.env -f docker-compose.yml up -d
docker compose --env-file /operator/path/nomosmart.env -f docker-compose.yml ps
```

The absolute `/operator/path` above is a placeholder, not a default config source.
Review the actual `migration` and `deployment-bootstrap` services before startup.
Flyway applies all applicable pending migrations. Review the delivered SQL before
an upgrade; an application rollback does not undo database changes.
Initial onboarding and `DEPLOYMENT_PHASE=operational` have different bootstrap
authority. Preserve bootstrap receipts and audit Jobs; idempotent bootstrap can
still perform bounded operational writes, which must be included in approval.

For an approved Helm upgrade, use the reviewed chart/values and correct explicit
context/namespace. Select the installed Helm version's supported failure rollback
flag, `--wait`, `--wait-for-jobs` and approved timeout. Check hooks/Jobs in the
render first. Use complete reviewed values with `--reset-values` across the authentication-contract transition;
retired settings must not be carried forward. Drift comparison remains required. Do not automatically retry a failed migration or upgrade.

A deployment created by the protocol installer keeps `installer.deploymentStage=operational`, which renders no
migration or bootstrap Job. When the target version adds migrations, upgrade twice with the same complete values:
first with `installer.deploymentStage=application` (keep `bootstrap.deploymentPhase=operational` and
`bootstrap.finalize.enabled=false`) and `--wait --wait-for-jobs`, then, after the migration Job reports the target
version and the Pods are ready, with `installer.deploymentStage=operational`. See step 4 of the
[upgrade guide](../UPGRADING.md#general-steps).

Worker and Beat Pods (including the standalone Beat) start only after the database reaches the release's migration
target, the same read-only check the Backend runs, and the release's bootstrap has finished. If only the image
changes and no migration runs, the new Pods wait in their `deployment-evidence` init container and stop with
`database_migration_target_missing` after `bootstrap.waitSeconds`; the previous Worker keeps running. The default
standalone Beat (`beat.haEnabled=false`) uses the `Recreate` strategy, so the old Beat stops as soon as the upgrade
starts and scheduled tasks pause until the migration has run and the new Beat is ready.

## Network and diagnosis

The edge is the normal entry point. Datastore ports remain internal. The optional
debug profile binds only `127.0.0.1`; enabling it requires a bounded diagnostic
scope. Example suffix on the same configured Compose invocation:

```sh
docker compose --env-file /operator/path/nomosmart.env -f docker-compose.yml --profile debug up -d debug-ports
```

Disable the debug service when finished. Never publish these ports on all host
interfaces. Inspect readiness, migration/bootstrap exit status, structured
Backend/Worker logs and Frontend proxy logs. For 504 errors, check Service
endpoints and both pod-to-pod directions before changing timeouts or restarting
stateful components. Do not turn a diagnostic into unapproved data repair.

## Shutdown, backup and rollback

Use `docker compose ... stop` for a non-destructive stop. Keep named volumes and
Secret/config custody. Do not use `down -v`, blanket prune, PVC deletion or Helm
uninstall as a rollback procedure. Deletion of data resources requires its own
inventory, approval and recovery plan.

Before a mutating release, retain a complete pre-deployment PostgreSQL backup
and prove restoration in an isolated environment. Include object storage,
OpenSearch, Neo4j, encrypted authentication settings and Secret recovery; PostgreSQL alone cannot restore
external artifacts. The external IdP/directory operator owns their separate recovery. Record protected row/resource counts and digest baselines
without secret values. A Helm application rollback does not undo SQL or Jobs.

### Role reuse and archive recovery

After a deleted local-role name is reused, a code-only rollback is prohibited.
Use a forward fix or coordinated restore of the complete pre-deployment
PostgreSQL backup and compatible application version. V031 archive cleanup also
requires coordinated external-store recovery after any destructive cleanup.
Check queued, running, and failed archive work before a release transition.

## Bounded document upload

HTTP document upload and file replacement use per-process receiving limits. The
PDF-processing policy is initialized separately as described in the main guide.

`NOMOSMART_UPLOAD_MAX_INFLIGHT=2`, `IO_CHUNK_KIB=64`, `METADATA_MAX_KIB=1024`,
`PART_HEADER_MAX_KIB=16`, `IDLE_TIMEOUT_SECONDS=60`, `TOTAL_TIMEOUT_SECONDS=600`
(all keys have the `NOMOSMART_UPLOAD_` prefix). Single-file limits are unchanged.
`DOCUMENT_UPLOAD_REQUEST_MAX_SIZE_MB` includes all multipart parts and framing;
omission derives the file limit plus 1 MiB. Helm generates the same value for the
edge and both applications from `ingress.documentUpload.requestMaxSizeMiB`.
Set other shared limits in `backend.env`, not conflicting Frontend overrides.

Scratch is **disk**, not tmpfs: Helm uses a non-memory emptyDir, Compose a named
volume mounted only on Backend at `/var/lib/nomosmart-upload`. The application
creates a private 0700 child, `/var/lib/nomosmart-upload/private`, with unlinked
0600 temporary files. Compose's existing privilege-dropping preparation grants
only this fixed mount's group access; no arbitrary-path chown is allowed.
No PVC or additional service is introduced. `NOMOSMART_UPLOAD_SCRATCH_MAX_MIB=256`
must cover slots × request limit + 16 MiB. Application reservations and free-space
checks are mandatory: emptyDir sizeLimit and a named volume are not hard disk
quotas. The process cannot fall back to unlimited RAM or disk.

These examples run one ASGI process per container. Do not add `--workers` or
share the scratch volume across processes/replicas without separately bounding
their combined reservations. CPU/RAM limits are not raised. New text uploads
reference their original S3 object rather than duplicating plaintext into JSONB;
legacy snapshots remain readable and no migration/backfill is needed.

### Independent Beat resources

`beat.resources` is optional. Omission, `null`, or `{}` keeps the legacy
`worker.resources` fallback, including compatible contract2 upgrades. A partial
object overrides only its supplied `requests` / `limits` fields; unspecified
CPU, memory and limits still inherit Worker. Empty child objects override nothing.
Beat alone needs much less than Worker; a dedicated Beat fits in
`{requests: {cpu: 100m, memory: 256Mi}, limits: {cpu: 500m, memory: 320Mi}}`.
The standalone Beat, HA Beat and capacity report use the same copied merge,
so resolving Beat never changes Worker resources or their capacity report.

To raise only this local Worker's CPU reservation, keep the complete existing
Beat resource object explicit in the release overrides:

```yaml
worker:
  resources:
    requests: {cpu: 500m}
beat:
  resources:
    requests: {cpu: 250m, memory: 512Mi}
    limits: {cpu: "1", memory: 1Gi}
```

These are example release overrides, not new global defaults. Both processes
retain a one-CPU limit in this example. The values schema rejects invalid object
shapes and quantity types; use Kubernetes server dry-run to validate resource
quantity syntax and request/limit relationships before an upgrade.


Private host-workflow state under `deploy/docker/.nomosmart-workflow/` remains
outside Git and package delivery. See the current Compose section above for prerequisites.


### Helm application node placement

The existing `nodeSelector` value applies to Backend, Frontend, Worker, both Beat variants, and migration/bootstrap/finalize Jobs. Its default `{}` leaves placement to the scheduler. Set matching node labels in environment-specific values when a constrained development or operations topology requires them. Operator-managed external services retain their own placement; check available nodes and keep HA affinity requirements in mind.

既有 `nodeSelector` 現在一致套用到後端、前端、Worker、兩種 Beat，以及 migration／bootstrap／finalize 工作。預設 `{}` 由排程器安排；需要指定節點時在環境 values 填入節點標籤。外部服務仍由操作人員管理其節點位置。

## Release package contract (v6)

Releases after 0.5.0 are published as signed **v6** packages (`schema_version` 6, package
type `nomosmart-signed-release`, purpose `signed-release`). A v6 package carries the
runtime files only. It is assembled with
`deploy/release/nomosmart-release assemble-signed-release` from a clean detached source,
after its release records are checked, then signed with OpenPGP. Verification covers the
signature, the closed file inventory, the dependency lock, the migration contract and the
image digests. The [protocol dependency lock](release/external-dependencies.protocol.lock.json)
has no mandatory Keycloak image.

Verify a downloaded package with a signer fingerprint obtained through an independent
trusted channel; the public key inside the package does not establish trust:

```sh
python3 deploy/release/nomosmart-release verify-package --package /operator/path/nomosmart-<version> \
  --purpose signed-release --trusted-fingerprint "$NOMOSMART_TRUSTED_FINGERPRINT"
```

The protocol installer accepts the same purpose in its release settings
(`purpose = "signed-release"`).

Historical formats keep their own contracts: v5 `local-risk-reviewed-release`
(`assemble-reviewed-local`, packages up to and including 0.5.0), v4 `local-verified-release`
(`assemble-local`) and v2/v3 production validation with their own lock. Do not use an
old package or manifest to verify a newer checkout. Unsigned protocol test candidates
are a separate package type; see [TEST-CANDIDATE.md](release/TEST-CANDIDATE.md).

既有部署相容性：Compose 啟動準備仍可為已掛載的舊版 IdP 憑證參照建立私有 tmpfs 檔案，供尚未升級的容器安全讀取。此相容處理不建立 Keycloak 服務，也不變更登入協定。既有容器更換憑證時應沿用其已核對的映像與掛載，先確認啟動腳本相容，再依維護計畫重啟；認證架構切換與資料庫升級仍走各自的升級程序。

## Current installer and package cleanup

Use `installer/nomosmart-one-click --protocol-config /operator/private/target.toml --init-config` to create new owner-only target and values files in an existing mode700 directory. It never overwrites files or changes directory permissions. Edit actual service/CA/Secret/directory references, then use `--plan-only`; apply only with the returned `--confirm-digest` or explicit `--yes`. The wrapper invokes the real protocol installer, stops at the administrator sign-in checkpoint (exit10), and does not finalize on the operator's behalf. Legacy `--config` and bundled-wrapper input fail before operations; direct Helm retains bundled support.

The protocol payload contains only the current installer import closure and examples. Original wrapper/CLI/templates are preserved with hashes in the archival inventory; explicitly marked old templates and inactive source remain for historical tests, outside current entry points and payloads. The local tunnel example forwards only datastore traffic. Configure any external OIDC service explicitly using the actual issuer and trusted TLS.

Legacy `nomosmart-release create` and `assemble-validation` reject the current protocol chart before reading keys, building or creating output. Historical `verify-package` and `assemble-local` remain available for older package formats.

The file-processing policy keeps historical policy and receipt evidence; policy version 2 exposes only document settings. Upgrade steps for it are in [UPGRADING.md](../UPGRADING.md). See [native PDF operations](../docs/NATIVE-PDF-OCR-OPERATIONS.md); no local PDF companion chart is required.
