# Upgrading NomoSmart

English | [繁體中文](UPGRADING.zh-TW.md)

This guide covers upgrading an existing NomoSmart deployment. Read
[General steps](#general-steps) first, then the notes for **every version between your
current version and the target**, newest first. What each version changed is in
[CHANGELOG.md](CHANGELOG.md).

Publishing a new version never updates an existing deployment. Upgrade one deployment at
a time, after reading that version's GitHub Release and the upgrade guide shipped with its
package.

## General steps

1. **Verify the package.** Check the published SHA-256, the OpenPGP signature and the
   image digests, and verify the package against a signer fingerprint obtained through an
   independent trusted channel (see [Package verification](README.md#before-you-install)).
2. **Keep what you need to recover.** Retain the existing data, configuration, encryption
   keys and TLS/CA materials, and review the difference between the current and target
   deployment.
3. **Stop old writers.** Pause old import and directory-sync producers and stop the old
   Workers and Beat. Update Frontend, Backend, Worker and Beat together so that two
   versions never write at the same time.
   - **Helm:** to stop the application, for example before the backups that a version's notes
     ask for, scale its four components to zero and wait until no application Pod is listed.
     The databases and other bundled services keep running, and `beat.haEnabled` makes no
     difference. Users cannot sign in until the upgrade is done.

     ```sh
     kubectl --context <context> -n <namespace> scale deployment --replicas=0 -l 'app.kubernetes.io/instance=<release>,app.kubernetes.io/component in (frontend,backend,worker,beat)'
     ```

     ```sh
     kubectl --context <context> -n <namespace> get pods --field-selector=status.phase=Running -l 'app.kubernetes.io/instance=<release>,app.kubernetes.io/component in (frontend,backend,worker,beat)'
     ```

     The next `helm upgrade` starts Worker and Beat again, and also Frontend and Backend when
     they have no autoscaler. **With `autoscaling.frontend.enabled` or
     `autoscaling.backend.enabled`, that component stays at zero**: the autoscaler pauses at
     zero, and the chart leaves the number of Pods to it. Scale it to its `replicaCount`
     yourself; the autoscaler then takes over again.

     - Frontend has an autoscaler: `helm upgrade --wait` reports success with that component
       still at zero. Scale after the last `helm upgrade` of the version.
     - Only Backend has an autoscaler: the new Frontend waits for a Backend, and
       `helm upgrade --wait` would time out. Scale Backend while the command is running.

     ```sh
     kubectl --context <context> -n <namespace> scale deployment --replicas=<replicaCount> -l 'app.kubernetes.io/instance=<release>,app.kubernetes.io/component=<frontend or backend>'
     ```

     In every case, check with `kubectl get deployment` that all four components are ready.
4. **Migrate the database forward.** Use the normal migration flow to reach the target
   version. Fresh databases start from the baseline and apply every later migration.
   Never edit historical SQL or drop history fields by hand.
   - The current target and checksum are declared in the
     [migration contract](deploy/migrations/release-contract.json).
   - **Compose:** installations created by an earlier version pin the old target in
     `deploy/docker/nomosmart.env`. Set `MIGRATION_REQUIRED_VERSION` and
     `MIGRATION_REQUIRED_CHECKSUM` to the target's values (see
     [Migration targets](#migration-targets)) before starting the new version; otherwise
     bootstrap stops with `database_migration_version_unexpected` and data is unaffected.
   - **Helm:** the chart of each version already defaults to its target. Use reviewed,
     complete values with `--reset-values`, not `--reuse-values`.
   - **Helm deployments created by the protocol installer, when the target adds
     migrations.** After the installer finishes, the deployment's values carry
     `installer.deploymentStage=operational`. At that stage the chart renders no migration
     or bootstrap Job, so an upgrade that only changes the image tags does not migrate: the
     new Backend Pods stop at `database_migration_target_missing` while the old Backend,
     Frontend and Worker keep serving, and data is unaffected. With the default standalone
     Beat (`beat.haEnabled=false`), the old Beat stops as soon as the upgrade starts, so
     scheduled tasks pause until both steps below are done. Upgrade in two steps with the same reviewed,
     complete values (new image tags included):
     1. Set `installer.deploymentStage=application`, keep `bootstrap.deploymentPhase` at
        `operational` and `bootstrap.finalize.enabled` at `false`, and upgrade with
        `--wait --wait-for-jobs`. Wait until the migration Job reports the target version and
        the bootstrap Job and Pods are ready.
     2. Set `installer.deploymentStage` back to `operational` and upgrade once more with
        `--wait`.

     Run `helm template` with the same options first to confirm that step 1 renders the
     migration and bootstrap Jobs. A version whose notes list no new migrations needs only
     one upgrade.

     The new Pods report `database_migration_target_missing` only after
     `bootstrap.waitSeconds` (600 seconds by default), so `helm upgrade --wait` can time out
     first. If you already tried a single upgrade, continue with step 1; no rollback is needed.
5. **Finish and check.** Check readiness, sign-in and that existing data can be read. A
   deployment that has already been finalized (`bootstrap.deploymentPhase` for Helm,
   `DEPLOYMENT_PHASE` for Compose, is `operational`) does not run finalization again after an
   upgrade, unless that version's notes ask for it. If it has not been finalized yet, complete
   bootstrap, normal-administrator sign-in and finalization first.

**Rollback.** Rolling back the application and rolling back the schema are different
operations. Do not drop new tables to downgrade, and do not let old Workers write data in
a newer format. Recover with retained snapshots and compatible versions.

Restoring only the database copy leaves the search index, object storage and graph with
what was written after the upgrade. The older version does not use that content, because
the restored database does not refer to it. Documents published after the upgrade are
missing after the rollback; publish them again. Documents that were switched to another version,
deactivated or deleted after the upgrade cannot be found in search until the OpenSearch snapshot
is restored too.

## Migration targets

| Version | Migration target | Checksum (Flyway) | New migrations |
| --- | --- | --- | --- |
| 0.6.7 | 095 | `651259154` | V095 |
| 0.6.6 | 094 | `62678933` | V094 |
| 0.6.5 | 093 | `-1164497295` | V077–V093 |
| 0.6.4 | 076 | `1639485671` | V076 |
| 0.6.3 | 075 | `-676671939` | none |
| 0.6.2 | 075 | `-676671939` | V075 |
| 0.6.1 | 074 | `211231438` | none |
| 0.6.0 | 074 | `211231438` | V071–V074 |
| 0.5.2 | 070 | `135363118` | none |
| 0.5.1 | 070 | `135363118` | none |
| 0.5.0 | 070 | `135363118` | V070 |
| 0.4.2 | 069 | `-1562058873` | V069 |
| 0.4.1 | 068 | `-1307752697` | V068 |
| 0.4.0 | 067 | `1913543487` | V064–V067 |
| 0.3.0 | 063 | `1135291166` | V062–V063 |
| 0.2.5 | 061 | `1514288448` | V058–V061 |
| 0.2.4 | 057 | `-398616135` | V057 |
| 0.2.3 | 056 | `99561060` | V054–V056; new databases start from the B054 baseline |
| 0.2.0–0.2.2 | 053 | — | V052–V053 |
| 0.1.0–0.1.2 | 051 | — | B051 baseline; existing databases keep V001–V051 |

A dash means the version's migration contract lists separate checksums for the baseline
and the migration path; use the contract shipped in that version's package.

## Version notes

### Upgrading to 0.6.7 (from 0.6.6)

- **Integration API: check applications that read citation titles.** The `title` of a `url_citation` is now the name of
  the cited document. An application that needs the beginning of the cited text reads `title` in `nomosmart:citation`.
  Use `nomosmart:referenced_documents` to list each document once. A retry with an `Idempotency-Key` used before the
  upgrade returns the stored response with the earlier titles.
- **Monitoring: use `/api/v1/ready` to notice a stopped Neo4j.** `/api/v1/ready/serving` no longer includes `neo4j`,
  so that Kubernetes keeps the Backend Pods in service without it.
- **One migration, V095.** Set `MIGRATION_REQUIRED_VERSION` to `095` and `MIGRATION_REQUIRED_CHECKSUM` to `651259154`
  (the Compose template and Helm values in the package already carry them). V095 adds one index to
  `active_version_manifests`. It is built without blocking writes, and no data is changed. If the
  migration is stopped halfway, run it again; it replaces the unfinished index. If it reports a failed migration to
  version 095, delete that entry in the application database first, then run the migration again:
  `DELETE FROM public.flyway_schema_history WHERE version = '095' AND NOT success`.
- **Before upgrading, take a PostgreSQL backup and an OpenSearch snapshot** with Frontend, Backend, Worker and Beat
  stopped, so that both hold the same moment. The snapshot steps are the same as in the
  [0.6.5 notes](#upgrading-to-065-from-064): the bundled OpenSearch of 0.6.6 also needs the override described there.
  Name the snapshot `pre-0.6.7`.
- **Helm deployments created by the protocol installer** upgrade in two steps so that V095 runs; see step 4 of
  [General steps](#general-steps).
- **Compose edge.** `up -d` recreates `edge`, which starts once Backend and Frontend are healthy, so the site is
  unreachable for about as long as those two take to start (around half a minute). A custom `EDGE_IMAGE` must be based
  on the official nginx image, version 1.27.3 or later. If you changed `BACKEND_EDGE_UPSTREAM` or
  `FRONTEND_EDGE_UPSTREAM`, use a Compose service name or a full DNS name; see
  [the deployment guide](deploy/README.md). If you use your own `nginx.conf.template` or `17-public-origin-config.sh`,
  take the 0.6.7 files and apply your changes again.
- **Helm with the CloudNativePG connection pooler.** The packages of 0.6.5 and 0.6.6 lack the template that creates the
  pooler, so with `postgresql.pooler.enabled=true` the application had no pooler to connect to. The 0.6.7 package
  contains it. If you turned the setting off or added the pooler yourself, review your values before upgrading.
- **Settings.** There are no new or removed settings, and no search index is rebuilt. Four indexes are added to Neo4j
  during deployment.
- **Behavior after the upgrade.**
  - The no-answer rate in reports can change, also for past periods, because unanswered questions in English now count
    and answers marked as needing revision no longer do in the overview.
  - The share of answers with citations can be lower, also for past periods, because only answers that really contain a
    citation count. Report dates follow the time zone of the browser, so the figures of a day can differ from before.
  - When the documents do not answer a question, the reply now normally starts with "無法確認" for a question in Chinese,
    or with "This cannot be confirmed" for any other language, in the Integration API as well
    (`nomosmart:answer_status` is unchanged). The no-answer rate, "Questions that need knowledge" and batch validation
    recognize unanswered questions by this opening. The model writes these replies, so a few may be worded differently
    and are then not counted. Replies stored before the upgrade keep their text, so
    earlier questions whose reply was worded differently are not listed until they are asked again.
  - Batches validated before the upgrade appear in the batch validation history. Running one again calls the models and
    can incur charges. A batch that named several documents asks the whole project when it is run again.
  - Existing data, sessions and API keys stay usable.
- **Rollback.** 0.6.6 does not start on a database that has V095. Going back means restoring the PostgreSQL backup taken
  before the upgrade, together with the 0.6.6 images and configuration, including the 0.6.6 edge files for Compose. With
  the application stopped, drop the application database and restore the backup into a new one; do not restore over the
  existing database. If documents were published, switched to another version, deactivated or deleted after the upgrade,
  also restore the OpenSearch snapshot, so that search matches the restored database. Use the 0.6.6 configuration and
  the snapshot `pre-0.6.7`: its indexes all still exist (`GET _snapshot/pre-upgrade/pre-0.6.7` lists them), so delete
  each one, then restore them as described in the 0.6.5 notes. The graph store does not need to be restored. Documents
  published after the upgrade must be published again after the rollback (see [Rollback](#general-steps)).
- Verify the package with `--purpose signed-release`, update the image tags to 0.6.7 and restart Frontend, Backend,
  Worker and Beat.

### Upgrading to 0.6.6 (from 0.6.5)

- **Integration API: change calling applications first.** `POST /api/public/v1/responses` always searches the whole
  project. Remove `nomosmart:scope` from requests; a non-null value answers `400 unsupported_parameter`. Read
  `nomosmart:referenced_documents` instead of `nomosmart:selected_document_ids` and
  `nomosmart:selected_document_version_ids`, which are removed. 0.6.5 already accepts requests without
  `nomosmart:scope`, so callers can stop sending it before the upgrade. To keep content apart, put it in different
  projects and grant each API key only its own.
- **One migration, V094.** Set `MIGRATION_REQUIRED_VERSION` to `094` and `MIGRATION_REQUIRED_CHECKSUM` to `62678933`
  (the Compose template and Helm values in the package already carry them).
  - V094 empties `selected_document_ids` and `selected_document_version_ids` of existing Integration API question
    records (`public_api_request_logs`). Records on legal hold keep their lists. Questions, answers, citations and every
    other field stay as they are, and questions asked in NomoSmart itself are not touched. Reports that read these two
    columns directly from the database find empty lists afterwards.
  - The lists cannot be rebuilt. Only the PostgreSQL backup taken before the upgrade still holds them.
  - Writes to `public_api_request_logs` wait until the migration ends. Its time and the WAL it writes grow with the
    size of the lists. To see the size beforehand:
    `SELECT count(*), sum(jsonb_array_length(selected_document_ids)) FROM public_api_request_logs WHERE jsonb_typeof(selected_document_ids) = 'array'`.
    For a very large database on Helm, raise `migration.activeDeadlineSeconds` (default 900).
  - The audit log entry `migration.chg625.public_api_document_lists` records how many records were cleared and kept.
- **Before upgrading, take a PostgreSQL backup and an OpenSearch snapshot** with Frontend, Backend, Worker and Beat
  stopped, so that both hold the same moment. The snapshot steps are the same as in the
  [0.6.5 notes](#upgrading-to-065-from-064): the bundled OpenSearch of 0.6.5 also needs the override described there.
  Name the snapshot `pre-0.6.6`.
- **Helm deployments created by the protocol installer** upgrade in two steps so that V094 runs; see step 4 of
  [General steps](#general-steps).
- **Settings.** There are no new or removed settings, and no search index is rebuilt.
- **Behavior after the upgrade.**
  - Project chat no longer offers a document selection. Conversations that list two or more documents, including those
    earlier versions started with all documents selected, can be read and exported but not continued.
  - Batch validation files for a project chat leave the `selected_document_ids` column empty or drop it.
  - API clients that read all documents or the serving status of a project in one call get at most 1,000 rows and
    continue with `X-Next-Cursor` or `next_cursor`.
  - Existing data, sessions and API keys stay usable. A retry with an `Idempotency-Key` used before the upgrade returns
    the stored response in the 0.6.5 format; a retry that carries a non-null `nomosmart:scope` answers
    `400 unsupported_parameter`.
- **Rollback.** After V094 has run, going back to 0.6.5 means restoring the PostgreSQL backup taken before the upgrade,
  together with the 0.6.5 images and configuration. With the application stopped, drop the application database and
  restore the backup into a new one; do not restore over the existing database. If documents were published, switched to another version,
  deactivated or deleted after the upgrade, also restore the OpenSearch snapshot, so that search matches the restored
  database. Use the 0.6.5 configuration and the snapshot `pre-0.6.6`: its indexes all still exist
  (`GET _snapshot/pre-upgrade/pre-0.6.6` lists them), so delete each one, then restore them as described in the 0.6.5
  notes. The graph store does not need to be restored. Documents published after the upgrade must be published again
  after the rollback (see [Rollback](#general-steps)).
- **Compose: if the Integration API answers `502` after only Backend was restarted**, restart `edge` as well.
- Verify the package with `--purpose signed-release`, update the image tags to 0.6.6 and restart Frontend, Backend,
  Worker and Beat.

### Upgrading to 0.6.5 (from 0.6.4)

- **Seventeen migrations, V077 to V093.** Set `MIGRATION_REQUIRED_VERSION` to `093` and
  `MIGRATION_REQUIRED_CHECKSUM` to `-1164497295` (the Compose template and Helm values in the package already carry
  them). Plan space and a maintenance window for the larger migrations:
  - V078 copies each version's layout and full text into the new table `document_version_artifacts`, adds citation
    counts to question records and drops the unused tables `revoked_auth_tokens` and `identity_reauth_flows`.
    Reserve free database space and WAL about equal to that content.
  - V082 removes the JSON copies that V078 moved. Until `VACUUM` reclaims the old rows, the database needs about
    twice the space of the large version content.
  - V080 and V090 fill reference tables from every chunk and from the question, validation, approval and public API
    records; V081 converts every stored embedding vector to float32 bytes and cleans chunk and step records; V084
    and V085 backfill graph counts and first publication times. Their time grows with the amount of data.
  - V086, V087 (48 indexes on deletion paths), V089 and V091 build their indexes with `CREATE INDEX CONCURRENTLY`:
    writes are not blocked, and on a large database these migrations take longer. If one is interrupted, running it
    again replaces the unfinished indexes. Deployments that run Flyway themselves keep passing
    `-postgresql.transactional.lock=false` (see the 0.6.2 notes).
  - V093 only changes the autovacuum settings of the largest tables; reads and writes continue.
- **Before upgrading, take a PostgreSQL backup and an OpenSearch snapshot.** Both are needed to go back to 0.6.4
  (see Rollback below). Stop Frontend, Backend, Worker and Beat first: the Backend also writes to OpenSearch when a
  document is published, so the backup and the snapshot then hold the same moment.
  - **Compose:** the bundled OpenSearch of 0.6.4 has no snapshot repository. Add an override that sets
    `path.repo: /usr/share/opensearch/snapshots` on the `opensearch` service and mounts a host folder there (writable
    by uid 1000; on Docker Desktop, where the host has no uid 1000, make the folder writable by all users, for
    example `chmod 777`, for the rollback window), recreate only OpenSearch
    (`docker compose ... up -d --no-deps opensearch`), register the folder (`PUT _snapshot/pre-upgrade` with
    `{"type": "fs", "settings": {"location": "/usr/share/opensearch/snapshots"}}`) and snapshot
    `{OPENSEARCH_INDEX_PREFIX}-*` (`nomosmart-*` when `OPENSEARCH_INDEX_PREFIX` is not set) with
    `include_global_state: false`, for example
    `PUT _snapshot/pre-upgrade/pre-0.6.5?wait_for_completion=true` with
    `{"indices": "nomosmart-*", "include_global_state": false}`. Keep the override and the folder for the rollback
    window: restoring needs the same override.
  - **Helm:** snapshot `{OPENSEARCH_INDEX_PREFIX}-*` with `include_global_state: false` to the chart's
    `opensearch.snapshot` repository (when enabled in `values.yaml`) or to your own OpenSearch snapshot repository.
- **Search indexes are rebuilt after the upgrade.**
  - Decide `OPENSEARCH_INDEX_SHARDS` (primary shards of each new search index, 1–1024, default 1) before upgrading:
    an index keeps its shard count once created, and the rebuild creates the new indexes with this value. Plan about
    10–50 GB per primary shard and a multiple of the data-node count (see
    [Search index sizing](deploy/README.md#search-index-sizing)).
  - After the migrations, the Worker rebuilds each Embedding Profile's indexes in the new layout from the vectors
    PostgreSQL keeps, about every 10 minutes until all profiles are done. To start it at once and wait for it, run
    `python -m app.deployment.rebuild_search_indexes` in the backend container. No model is called. Search keeps
    using the old indexes until a profile's new index is complete and checked; then the old indexes of that profile
    are deleted.
  - While the rebuild runs, OpenSearch needs free space about equal to the size of the existing indexes.
  - The Worker also removes old versions, inactive documents and leftovers of failed publishing from the published
    index, and fills the new document name index `{OPENSEARCH_INDEX_PREFIX}-document-titles` with every existing
    document. Until that index is complete, question routing and name matching also read the documents still queued,
    so their results stay the same. `python -m app.deployment.retire_unpublished_index_documents` repeats the
    published index cleanup for all documents and can run more than once.
  - With one data node, existing indexes move to 0 replicas and the cluster returns to green.
- **Compose.**
  - Docker Engine 25 or later is required: the health checks use `start_interval`.
  - Start 0.6.5 with `docker compose ... up -d --remove-orphans`, which removes the `opensearch-plugin-init`
    container that 0.6.4 left behind.
  - Put every value you change in `deploy/docker/nomosmart.env`. The Compose file no longer lists settings whose
    default equals the application default, so such a value exported only in the shell no longer reaches the
    Backend, Worker and Beat.
  - New optional settings; their defaults keep a small deployment working: `COMPOSE_LOG_MAX_SIZE` (`10m`),
    `COMPOSE_LOG_MAX_FILES` (5), `BACKEND_WORKERS` (2), `OPENSEARCH_INDEX_REPLICAS` (`auto`),
    `OPENSEARCH_INDEX_SHARDS` (1), `NOMOSMART_DOCUMENT_MAX_TEXT_TOKENS` (290000), `NOMOSMART_API_THREADS` (40),
    `NOMOSMART_REPORT_QUERY_TIMEOUT_SECONDS` (30) and `NOMOSMART_DB_POOLER_MODE` (`none`; Compose connects to
    PostgreSQL directly).
  - Optional PostgreSQL tuning: `POSTGRES_SHARED_BUFFERS`, `POSTGRES_MAX_CONNECTIONS`,
    `POSTGRES_EFFECTIVE_CACHE_SIZE`, `POSTGRES_WORK_MEM`, `POSTGRES_MAINTENANCE_WORK_MEM`, `POSTGRES_MAX_WAL_SIZE`,
    `POSTGRES_RANDOM_PAGE_COST`, `POSTGRES_AUTOVACUUM_MAX_WORKERS`, `POSTGRES_AUTOVACUUM_VACUUM_COST_LIMIT` and
    `POSTGRES_MAX_PARALLEL_WORKERS_PER_GATHER`. Unset, PostgreSQL keeps its own defaults; the template shows values
    for a 64 GB host. Restart the `postgresql` service after a change. Keep the total connections, Backend processes
    × (`NOMOSMART_DB_POOL_SIZE` + `NOMOSMART_DB_MAX_OVERFLOW`) plus Worker and Beat, below `max_connections`.
  - Upload limits: the template sets `NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB` and `MAX_UPLOAD_SIZE_MB` to 45 (the
    native PDF OCR input limit). A `nomosmart.env` copied from an earlier template keeps 100; set both to 45 unless
    an administrator set the settings-page upload limit above 45, in which case keep a matching value.
  - Memory limits: the template and the Compose file now use `FRONTEND_MEM_LIMIT=320m`, `BACKEND_MEM_LIMIT=1792m`,
    `WORKER_MEM_LIMIT=2240m` and `BEAT_MEM_LIMIT=320m`. Values set in an existing `nomosmart.env` stay as they are.
    `BACKEND_MEM_LIMIT` covers all `BACKEND_WORKERS` processes; raise it with more processes.
  - No longer used and safe to delete after the upgrade: the secret files `celery_result_backend` and
    `celery_broker_url` in `deploy/docker/generated/current/`, the settings `CELERY_RESULT_BACKEND`,
    `OPENSEARCH_REPOSITORY_S3_URL` and `OPENSEARCH_REPOSITORY_S3_SHA256`, the volume `<project>_opensearch_plugins`
    and Redis database 1. Leaving them in place does no harm. If you keep your own copy of `docker-compose.yml`,
    start again from the 0.6.5 file.
- **Helm.**
  - **Deployments created by the protocol installer** upgrade in two steps so that the migrations run; see step 4 of
    [General steps](#general-steps).
  - **`values-prod.yaml`** now turns on `postgresql.pooler` and sizes PostgreSQL for a reference node with 256 GB of
    memory and 32 cores (requests 16 CPU and 192Gi, limits 32 CPU and 240Gi, with matching `postgresql.parameters`).
    On a smaller node, lower the parameters and resources by the ratios in the file's comments before upgrading.
  - **PostgreSQL pooler** (`postgresql.pooler.enabled=true`, needs `postgresql.operator.enabled`). Before turning it
    on: the certificate in `postgresql.tls.secretName` must also name `<fullname>-postgresql-pooler-rw`; the Secret
    named by `postgresql.tls.replicationSecretName` must hold `ca.key`, which CloudNativePG uses to sign PgBouncer's
    client certificate, and that key must be an ECDSA key in SEC1 format (`BEGIN EC PRIVATE KEY`); with
    `secrets.existingSecret`, add `NOMOSMART_DATABASE_DIRECT_URL` (the direct connection to
    PostgreSQL) to that Secret and point `DATABASE_URL` at `<fullname>-postgresql-pooler-rw`. To keep direct
    connections, set `postgresql.pooler.enabled=false`. Migrations always connect directly. The chart's network
    policies identify the PgBouncer Pods by the `cnpg.io/poolerName` label that CloudNativePG sets; use the same
    label in your own policies.
  - In CloudNativePG mode the chart's PostgreSQL PodDisruptionBudget is now named
    `<fullname>-postgresql-availability` and counts only the PostgreSQL instances, not the PgBouncer pods; Helm
    removes the old one during the upgrade. `--wait` now finishes with Helm 4.
  - `migration.backoffLimit` now defaults to 6 (was 1). On a first CloudNativePG install the migration Job can
    start before CloudNativePG has created the database role; the retries wait for it. A value you set yourself is
    kept.
  - `postgresql.parameters` accepts PostgreSQL parameters for the bundled server, standalone or CloudNativePG. The
    chart's own `ssl*`, `password_encryption`, `wal_level`, `synchronous_commit`, `listen_addresses` and `port`
    cannot be set there. Changing most parameters restarts PostgreSQL.
  - Memory limits default to Frontend 320Mi, Backend 768Mi and Worker 2240Mi; a Beat without `beat.resources`
    follows the Worker as before. Review overrides of these values.
  - `ingress.profile` defaults to `ingress-nginx`, which renders the same annotations as 0.6.4. With
    `ingress.profile: generic` or `gatewayApi.enabled=true` outside the operational phase, set the onboarding
    allowlist on your controller or Gateway and `bootstrap.onboardingAllowlistEnforcedBy: controller`; otherwise the
    chart does not render. HTTPS redirect, upload size and Public API timeouts are then also set on the controller
    or Gateway (see `deploy/README.md`).
  - The Helm secret key `CELERY_RESULT_BACKEND` is no longer used and `CELERY_BROKER_URL` is optional; an existing
    Secret that still holds them keeps working. The OpenSearch S3 repository plugin is installed only when
    `opensearch.snapshot.enabled=true`.
- **Behavior after the upgrade.**
  - Changing an Embedding model first runs a background estimate; API clients send its `estimate_id` with the
    consent. A vector rebuild still running when the upgrade starts stops with `embedding_rebuild_upgrade_restart`
    and the project returns to its previous model; change the model again if needed.
  - A soft-deleted residue cleanup planned before the upgrade answers `soft_residue_reference_changed`; plan it
    again.
  - System-wide reports without dates cover the last 30 days, and a system-wide range may span at most 366 days.
  - The project graph opens by layer: clients that read DocumentVersion, Chunk or Tag nodes from
    `GET /api/v1/projects/{id}/graph` read them from `graph/neighbors` of a document.
  - The unpaged `GET /api/v1/projects/{project_id}/serving-status` returns `null` graph node and edge counts; use
    the paged form when you need them.
  - Questions need Redis for the conversation lock; while Redis is unavailable they answer
    `503 conversation_lock_unavailable`.
  - `NOMOSMART_DOCUMENT_MAX_TEXT_TOKENS` applies when a document is processed or its full text is saved: a longer
    document stops at the end of station 1. Documents already processed stay as they are.
  - Existing data, sessions and API keys stay usable.
- **Rollback.** After the migrations have run, going back to 0.6.4 means restoring the PostgreSQL backup and the
  OpenSearch snapshot taken before the upgrade, together with the 0.6.4 images and configuration. The search index
  rebuild deletes the old indexes once it switches, so the database backup alone is not enough. Documents published
  after the upgrade must be published again after the rollback (see [Rollback](#general-steps)).
  The graph store keeps its data layout in 0.6.5 and does not need to be restored.
  - **Compose:** with the 0.6.4 configuration and the snapshot override, start OpenSearch only, then restore with
    `POST _snapshot/pre-upgrade/pre-0.6.5/_restore?wait_for_completion=true` and
    `{"indices": "nomosmart-*", "include_global_state": false}` (use your prefix and snapshot name); the call returns
    when the restore has finished, and 0.6.4 starts after that. Delete an index
    first only if one with the same name still exists; after the rebuild has switched, the old indexes are already
    gone. The indexes 0.6.5 created (names ending in `-l3`, and `{OPENSEARCH_INDEX_PREFIX}-document-titles`) stay;
    0.6.4 does not read them, and they can be deleted when the rollback window ends.
- Verify the package with `--purpose signed-release`, update the image tags to 0.6.5 and restart Frontend, Backend,
  Worker and Beat.

### Upgrading to 0.6.4 (from 0.6.3)

- One migration, V076, adds the nullable column `revoke_reason` to `auth_sessions`, which records why a session
  ended. Set `MIGRATION_REQUIRED_VERSION` to `076` and `MIGRATION_REQUIRED_CHECKSUM` to `1639485671` (the Compose
  template and Helm values in the package already carry them). The column has no default, so the table is not
  rewritten; sessions that ended before the upgrade keep an empty reason.
- **Helm deployments created by the protocol installer** upgrade in two steps so that V076 runs; see step 4 of
  [General steps](#general-steps).
- **Rollback.** After V076 has run, going back to 0.6.3 means restoring the database copy taken before the upgrade
  together with the 0.6.3 images and configuration. Take that copy before upgrading. Documents published after the
  upgrade must be published again after the rollback (see [Rollback](#general-steps)).
- **Disabled accounts.** While an account stays disabled, a session that ended because the account was disabled
  now answers `403 user_disabled` instead of `401 session_expired`, and `GET /api/v1/auth/session` returns the new
  field `reason` (`"account_unavailable"` or `null`). Clients that treat any `401` as "sign in again" should also
  handle this `403`.
- **Frontend settings without effect.** `FRONTEND_OIDC_ISSUER_URL`, `FRONTEND_OIDC_INTERNAL_ISSUER_URL`,
  `FRONTEND_OIDC_CLIENT_ID`, `FRONTEND_OIDC_AUDIENCE` and `NEXT_PUBLIC_OIDC_*` are no longer read. You can delete
  them from `nomosmart.env` and from `frontend.env` in Helm values; leaving them in place does no harm. OIDC sign-in
  stays configured in the identity settings.
- **Helm Worker heartbeat.** The Worker now writes its liveness file in the subdirectory `heartbeat` of
  `worker.heartbeatDirectory` (default `/run/nomosmart-worker/heartbeat`). The value and the probe command are
  unchanged; no action is needed. Compose is unchanged.

### Upgrading to 0.6.3 (from 0.6.2)

- No database migration; the migration target stays 075 (checksum `-676671939`). Helm deployments upgrade once
  (see step 4 of the [general steps](#general-steps)).
- **Worker and Beat wait for the migration target (Helm).** The `deployment-evidence` init container of the
  Worker, Beat and standalone Beat Pods now also checks, read-only, that the database has reached the release's
  migration target, as the Backend does. If a later upgrade changes only the image and skips a needed migration,
  the new Pods wait up to `bootstrap.waitSeconds` and stop with `database_migration_target_missing`; the previous
  Worker keeps running and data is unaffected. The default standalone Beat (`beat.haEnabled=false`) is replaced,
  not rolled, so it stops until the migration has run (see step 4 of the [general steps](#general-steps)).
- **Worker heartbeat directory.** The Worker's liveness file is now `nomosmart-worker-heartbeat` in
  `/run/nomosmart-worker`, set by `NOMOSMART_WORKER_HEARTBEAT_DIR`. The probe commands are unchanged.
  - **Compose:** the 0.6.3 `docker-compose.yml` mounts a 1 MiB tmpfs there for the Worker. If you keep your own
    copy of the Compose file, take over the Worker's new `tmpfs` entry and `NOMOSMART_WORKER_HEARTBEAT_DIR`.
    To use another absolute path, set `NOMOSMART_WORKER_HEARTBEAT_DIR` in the shell or the Compose `.env` file,
    not in `nomosmart.env`, so the mount and the setting change together.
  - **Helm:** the chart mounts a memory `emptyDir` at the new value `worker.heartbeatDirectory` (default
    `/run/nomosmart-worker`). It must be an absolute path other than `/`, `/tmp` or `/run`.
  - The image creates the default directory, so a deployment still running the 0.6.2 Compose file or chart keeps
    working with the 0.6.3 image unless its root filesystem is read-only.
- **Rollback to 0.6.2.** Without a new migration, rolling back means running the 0.6.2 images, Compose file or
  chart again with the 0.6.2 values; the database stays as it is.

### Upgrading to 0.6.2 (from 0.6.1)

- One migration, V075, adds lookup indexes and removes a duplicate index. Set `MIGRATION_REQUIRED_VERSION` to
  `075` and `MIGRATION_REQUIRED_CHECKSUM` to `-676671939` (the Compose template and Helm values in the package
  already carry them). V075 builds each index with `CREATE INDEX CONCURRENTLY`: writes continue while it runs, and
  on a large database the migration takes longer. If it is interrupted, running it again replaces the unfinished
  indexes.
- **Deployments that run Flyway themselves** must pass `-postgresql.transactional.lock=false`; otherwise the
  migration waits forever. The Compose migration service and the Helm migration Job already pass it.
- **Helm deployments created by the protocol installer** upgrade in two steps so that V075 runs; see step 4 of
  [General steps](#general-steps).
- **Rollback.** After V075 has run, going back to 0.6.1 means restoring the database copy taken before the upgrade
  together with the 0.6.1 images and configuration. Take that copy before upgrading. Documents published after the
  upgrade must be published again after the rollback (see [Rollback](#general-steps)).
- **Emergency account name.** Compose, the application default and the installation package now use one
  emergency account name, `nomosmart-emergency` (Compose used `emergency-admin` before). A Compose deployment
  that relied on the old default and wants to keep it sets `AUTH_EMERGENCY_USERNAME=emergency-admin` in
  `deploy/docker/nomosmart.env`. The installation handoff no longer prints a temporary emergency password; the
  emergency account is still activated only through the deployment CLI.
- **Settings without effect.** `AUTH_INGRESS_ATTEMPTS_PER_MINUTE`, `OIDC_JWKS_URL` and `OIDC_AUDIENCE` are no
  longer read. You can delete them from `nomosmart.env` and from Helm values overrides; leaving them in place does
  no harm. Sign-in limits now count attempts per account name, up to `AUTH_LOGIN_ATTEMPTS_PER_MINUTE`.
- **Helm values without effect.** `*.persistence.retain`, `postgresql.external.port`,
  `frontend.env.NEXT_PUBLIC_APP_ORIGIN`, `frontend.env.FRONTEND_APP_ORIGIN`, `postgresql.operator.deploymentName`,
  `postgresql.cluster.minSyncReplicas`, `postgresql.cluster.maxSyncReplicas`, `bootstrap.breakGlassPasswordKey`,
  `opensearch.cluster.shardReplicas`, `auth.serviceUsername` and `auth.servicePasswordSecretKey` of OpenSearch and
  Neo4j, and `ingress.adminAnnotations` were removed from the chart. Values files that still set them keep
  working; you can delete them. The Frontend origin always comes from `global.publicOrigin`.
- **No embedding in other sites.** NomoSmart pages can no longer be shown inside another site's frame (`iframe`).
  Link to NomoSmart instead.
- **Bundled PostgreSQL in Helm.** Without the CloudNativePG operator, the application and the migration Job now
  verify the database server certificate (`sslmode=verify-full`). A certificate you supply in
  `postgresql.tls.secretName` must name the Service host `<fullname>-postgresql`; check it before upgrading.
- **Images.** The Backend image no longer contains `curl` and the Frontend image no longer contains the `openssl`
  command. Change custom probes or scripts that call them inside the containers, for example use `python3` in the
  Backend container.
- **Probes.** The Helm Backend readiness probe now uses `GET /api/v1/ready/serving`, which leaves out the Worker
  heartbeat, so the API keeps serving while a Worker is stuck. `GET /api/v1/ready` is unchanged and still includes
  the Worker. The Worker probe in Compose and Helm reads a heartbeat file
  (`python3 -m app.worker_heartbeat --max-age 60`); the Helm Worker mounts an `emptyDir` at `/tmp` for it.
- **Helm.** With HPA on, the Backend and Frontend Deployments no longer set `replicas`. With
  `persistence.enabled=false`, OpenSearch and Neo4j use `emptyDir` and create no PVC. Installing directly with Helm
  names the deployment record `<release>-<appVersion>` instead of `<release>-<revision>`; installer deployments are
  unchanged. `neo4j.heap.initialSize` and `neo4j.heap.maxSize` default to 512m; keep them within the Neo4j memory
  limit.
- **Knowledge graph constraints.** `bootstrap ensure` creates unique constraints and indexes for knowledge graph
  nodes. If a node type already has duplicate ids, it creates a plain index instead and lists up to 20 duplicate
  ids in the `graph_schema` output on stderr. Resolve those nodes; the next `bootstrap ensure` then creates the
  unique constraint. A failure in this step does not stop the deployment.
- **People search.** Searching people in System Management needs People view, or both view and edit of the
  Identity or Project settings area. Roles with People view keep searching as before; roles with view and edit of
  Identity or Project settings can now also search when they link identities or add project members.
- **API.** `GET /api/v1/ready/serving` is new. The validation run list returns an empty `items` for each run; read
  questions from `/items`. Reading another member's validation run through the project routes answers 404 instead
  of 403 unless the caller is the project Owner. Internal citations add `document_title`, notifications add
  `document_title` and `version_label`, and `GET /api/v1/users` and `GET /api/v1/approvals/my-submissions` accept
  the optional `directory_source_id` and `latest_only`. External API responses are unchanged.
- Replay records for `Idempotency-Key` written before the upgrade keep replaying until they expire (24 hours by
  default). Existing data, sessions and API keys stay usable.
- Verify the package with `--purpose signed-release`, update the image tags to 0.6.2 and restart Frontend, Backend,
  Worker and Beat.

### Upgrading to 0.6.1 (from 0.6.0)

- No database migration; the migration target stays 074 (checksum `211231438`).
- **New optional settings.** `NOMOSMART_TAGGING_MAX_CONCURRENCY` (default 1) and
  `NOMOSMART_PROVIDER_RETRY_MAX_ATTEMPTS` / `NOMOSMART_PROVIDER_RETRY_MAX_WAIT_SECONDS` (default 0 / 30) keep
  the 0.6.0 behavior until you change them. See `deploy/README.md` before raising them: more calls at once must
  stay within the model provider's rate limit, and a resend after a 503 or 529 may be billed again.
- **Settings without effect.** `APP_HOST`, `APP_PORT`, `S3_PATH_STYLE_ACCESS`, `OIDC_DISCOVERY_URL`,
  `OIDC_CLIENT_ID`, `OIDC_FRONTEND_CLIENT_ID`, `AUTH_MODE`, `AUTH_DISPLAY_NAME`,
  `AUTH_ACTIVITY_INTERVAL_SECONDS`, `BREAK_GLASS_USERNAME`, `BREAK_GLASS_SYSTEM_ADMIN_GROUP`,
  `IDENTITY_SYNC_ENABLED`, `IDENTITY_SYNC_SCHEDULE`, `DEFAULT_TIMEZONE` and `STAGING_INDEX_TTL_DAYS` are
  no longer read. You can delete them from `nomosmart.env` and from Helm values overrides; leaving them in
  place does no harm. Directory sync timing stays in System Management → Identity.
- **`S3_USE_SSL` is no longer read.** TLS to S3 follows the `S3_ENDPOINT_URL` scheme. Production still
  requires an `https://` endpoint and `S3_VERIFY_TLS=true`. You can delete `S3_USE_SSL` from `nomosmart.env`
  and from Helm values overrides; leaving it in place does no harm.
- **Emergency access status.** The alert route evidence shows as configured only when
  `BREAK_GLASS_ALERTING_EVIDENCE` names an alert route. Installations where it is empty or a `CHANGE_ME`
  placeholder (for example test environments) now show that action is needed; set the value to clear it.
  Production installations already set it.
- **Full-text editing follows role templates.** Members whose custom template lacks "Edit chunks and tags"
  can no longer edit a document's full text. Give that operation to the templates of members who should
  keep it. Project Owners can edit the full text, also when their member role is Viewer; the built-in Editor
  template is unchanged.
- **Directory filters.** The next time identity settings are saved, the user and group filters must be LDAP
  filters in parentheses (for example `(objectClass=inetOrgPerson)`). Sign-in and sync with the settings in
  use are unaffected.
- **Helm.** `imagePullSecrets`, `nodeSelector` and `tolerations` now reach every Pod, including bundled
  data services and jobs; `podAnnotations` and `affinity` reach the application Deployments and jobs.
  Review these values before upgrading if they were set only for some workloads.
- **API.** Document and version responses no longer include `storage_bucket` and `storage_key`. The
  validation run progress view and the items endpoint are new; existing reads are unchanged.
- **HTTP data sources in `100.64.0.0/10`.** HTTP data sources at addresses in this range (used by some VPNs
  and carrier-grade NAT) are now refused like other private addresses. If a source must stay there, add the
  range to `HTTP_SOURCE_ALLOWED_CIDRS` or its host to `HTTP_SOURCE_ALLOWED_HOSTS` before upgrading.

### Upgrading to 0.6.0 (from 0.5.2)

- Four migrations run in order. V071 adds the Tagging model type, project Tagging models and
  project prompts; V072 adds the Embedding rebuild records; V073 splits the System management
  permission into areas; V074 adds project role templates. Set `MIGRATION_REQUIRED_VERSION`
  to `074` and `MIGRATION_REQUIRED_CHECKSUM` to `211231438` (the Compose template and Helm
  values in the package already carry them).
- **Re-grant system management access.** After the upgrade only the system-admin role holds
  system management. Every other role keeps its other permissions (Knowledge Projects,
  Reports, project archive, model and cost details, approval administration) but loses
  System management. A system-admin member opens System Management → Members & roles → Permission Matrix
  and grants each role the areas it needs (People, Identity, AI, Documents, Question
  answering, Project settings, Approvals, API keys, General, Status, Project roles) and, if
  needed, All-project report scope. The audit log entry
  `migration.chg513.system_management_area_permissions` lists the roles that lost access and
  what they had.
- Only system-admin members can change the permission matrix. Administrators who manage
  people cannot change roles or users that hold more than they do.
- Project members keep exactly what they could do: Editors and Viewers move to the built-in
  Editor and Viewer role templates. Owners can give members custom templates afterwards.
- **Tagging needs a Tagging model.** Automatic tagging no longer uses the Chat model. Register
  a Tagging model and set it as the system default (or per project) before documents are
  processed again; otherwise tagging stops with `tagging_model_required`. Creating a project
  now requires a Tagging model.
- Changing a project's Embedding model rebuilds its vectors after the user agrees; the project
  is locked while it runs. Plan Embedding changes outside working hours for large projects.
- API changes are additive except for the permission checks above (see the CHANGELOG).
  Existing API keys, sessions and data stay usable.
- Verify the package with `--purpose signed-release`, update the image tags to 0.6.0 and
  restart Frontend, Backend, Worker and Beat.

### Upgrading to 0.5.2 (from 0.5.1)

- No database migration. The migration target stays 070, so `MIGRATION_REQUIRED_VERSION`
  and `MIGRATION_REQUIRED_CHECKSUM` do not change.
- Verify the package with `--purpose signed-release`, as for 0.5.1.
- Update the image tags to 0.5.2 and restart Frontend, Backend, Worker and Beat; existing
  data, sessions and API keys stay usable.
- After upgrading, publishing returns once the published content is searchable.

### Upgrading to 0.5.1 (from 0.5.0)

- No database migration. The migration target stays 070, so `MIGRATION_REQUIRED_VERSION`
  and `MIGRATION_REQUIRED_CHECKSUM` do not change.
- Verify the package with `--purpose signed-release`. The package no longer contains an
  `evidence/` directory; its `release-manifest.json` lists the runtime files, images and
  signer.
- If you use the protocol installer, set `purpose = "signed-release"` in its release
  settings.
- Update the image tags to 0.5.1 and restart Frontend, Backend, Worker and Beat; existing
  data, sessions and API keys stay usable.

### Upgrading to 0.5.0 (from 0.4.2)

- V070 only adds `users.last_login_at` (nullable) and fills it from the audit log with
  each user's latest successful sign-in. No tables are added; users who never signed in
  stay empty.
- The interface is redesigned. Screens, names and navigation changed, so update user
  guides, screenshots and any browser automation that relies on page structure. The API
  only adds fields and endpoints; existing integrations keep working.
- Pending approvals are due 48 hours after submission, the same threshold as the existing
  "over 48 hours" warning; no setting is added.

### Upgrading to 0.4.2 (from 0.4.1)

- V069 only adds five question-answering settings (Top K 5, Top P 1.0, minimum score 0,
  reranking off, no reranker model), a per-project reranking switch (off), two retrieval
  trace fields, and allows the Reranker model type. No tables are added. Existing
  projects keep reranking off.
- Sub-questions now retrieve K chunks (default 5) instead of 2, so the answer model may
  receive more content.
- When `/responses` does not send `nomosmart:top_k`, the system setting
  `retrieval_top_k` is used (default 5, as before).
- A reranker service is not part of the installer; deploy it separately if you enable
  reranking.

### Upgrading to 0.4.1 (from 0.4.0)

- Manager delegates are removed. `PUT /api/v1/users/{id}` returns `422` when it receives
  `manager_delegate_*` fields, so remove them from integrations. Reviews already assigned
  to a delegate stay with that delegate.
- In a project whose only Project Owner is the submitter, the Owner stage has nobody to
  review: new submissions are refused (`no_other_project_owner`). Add a second Project
  Owner. Submissions already at that stage can be returned from Approval administration
  with the "nobody can handle" filter.
- V068 only adds the review route fields, the Owner fallback setting (off) and the
  Approval administration permission for the built-in `system-admin` role. No tables are
  added; existing submissions keep their reviewers.

### Upgrading to 0.4.0 (from 0.3.0)

- **Unique document names.** V064 requires live document names to be unique across all
  projects (compared after trimming, NFKC normalization and lowercasing; deleted
  documents and documents linked from another project are excluded). If duplicates exist,
  V064 fails, rolls back, and the database stays at 063 (Flyway reports
  `could not create unique index "uq_documents_title_key_live"`, SQL State 23505).
  0.3.0 has no rename screen: delete the extra duplicates in 0.3.0 or ask a database
  administrator to rename them before upgrading. The version's upgrade guide includes a
  pre-check query.
- **Existing documents** keep answering questions but have no stations or references.
  After the upgrade, run `python -m app.deployment.backfill_relations` once in the
  Backend container to add supersede relations (safe to repeat). Ordinary references
  appear after re-extracting a document (a new version). Versions returned before the
  upgrade cannot be edited directly; create a revision.
- **Reviews.** A submission can no longer be cancelled; the reviewer returns it. A
  document under review cannot be deleted.
- Question-answering options (reference routing, reference expansion, sub-questions) are
  system settings, not environment variables.

### Upgrading to 0.3.0 (from 0.2.5) — breaking changes

- **Data services.** FTP, FTPS and SFTP data services are removed. Move them to S3 or the
  HTTP API before upgrading. Existing ones stay visible but fail with
  `unsupported_protocol`.
- **API.** The old chat endpoints return 404. Use the Open Responses endpoints:

  | Before 0.3.0 | From 0.3.0 |
  | --- | --- |
  | `POST /api/public/v1/projects/{id}/chat` | `POST /api/public/v1/responses` with `model: "nomosmart:project/{id}"` |
  | `POST /api/public/v1/projects/{id}/chat/stream` | The same, with `"stream": true` |
  | `POST /api/public/v1/chat/responses/{id}/feedback` | `POST /api/public/v1/responses/resp_{id}/feedback` |
  | `POST /api/v1/projects/{id}/chat/query` (chat test) | `POST /api/v1/responses` |

  `Idempotency-Key` is optional. Responses and errors use the Open Responses format.
- **Helm.** Delete the `ftpsCa` and `sftpKnownHosts` values; the values schema rejects
  them. **Compose:** delete `FTPS_CA_CERT_PATH`, `FTPS_CA_DIRECTORY`,
  `SFTP_KNOWN_HOSTS_PATH`, `SFTP_KNOWN_HOSTS_FILE` and their mounts.
- New optional settings with defaults: `CHAT_HISTORY_MAX_TURNS` (5),
  `CHAT_HISTORY_MAX_CHARACTERS` (12000), `VALIDATION_SCENARIO_MAX_TURNS` (20).
- V062 and V063 only add columns.

### Upgrading to 0.2.5 (from 0.2.4)

- V061 switches existing OpenAI chat and judge models to the Responses API, records the previous
  mode in `config.api_mode_migrated_from`, clears their saved connection-test result and writes one
  `ai_model.api_mode_migrated` audit row per model. Its NOTICE output flags models whose base URL is
  not `api.openai.com`: if such a model points to a proxy that only supports Chat Completions, change
  its provider to vLLM or Custom. Test every migrated model again after the upgrade.
- V059 only drops the retired Keycloak column defaults. V060 writes the recorded creator into
  document versions that have none, marked `version_created_by_source = "V060"`.
- Every project needs an active OCR model with native PDF capability. Creating a project,
  or changing its chat, embedding or OCR model, is refused without one
  (`project_model_configuration_required`).
- V058 only adds indexes; writes to the indexed tables wait while each index is built, so
  run it in the normal upgrade window.

### Upgrading to 0.2.4 (from 0.2.3)

- Administration API clients must send the settings version condition; without it they
  receive `428`. Update such clients.

### Upgrading to 0.2.3 (from 0.2.2)

- **PDF processing.** Local OCR, text extraction, rasterization, page splitting and
  automatic fallbacks are retired. Every new PDF, including PDFs with selectable text,
  needs a compatible native document model. Configure its capabilities, prices and output
  budgets; input counting and generation may incur charges. Old OCR models, receipts,
  usage and policies are kept as history, and old unfinished work is not silently turned
  into new paid requests. See [PDF recognition operations](docs/NATIVE-PDF-OCR-OPERATIONS.md).
- **Sign-in.** Authentication contract 2: choose external OIDC or LDAP/AD and supply the
  directory sync and administrator group settings. Users, internal UUIDs, roles and
  history are kept; Keycloak Admin API is no longer needed. Remove the retired
  `keycloak.*` Helm values. Existing browser sessions must sign in again. See the
  [authentication guide](docs/AUTHENTICATION.en.md).
- Private images on GHCR need a registry account or `imagePullSecret` with read access.

### Upgrading to 0.2.2 (from 0.2.1)

- Apply the new NGINX proxy template. Custom proxies need the HTTP/1.1 streaming settings
  for the CSV paths. When using an internal OIDC token endpoint, set `OIDC_TOKEN_URL` as
  in the new template.
- The approval API prefers `submitter_id`; `editor_id` remains an alias.
- Packages use schema 5 and are verified with the bundled verifier and an independently
  trusted signer fingerprint.

### Upgrading to 0.2.1 (from 0.2.0)

- Knowledge document uploads accept only PDF, UTF-8 TXT and Markdown; convert other files
  first.
- FTPS needs a valid certificate matching the host name.

### Upgrading to 0.2.0 and 0.1.x

- No special steps beyond the [general steps](#general-steps). Keep the existing
  configuration, secrets, TLS/CA material and persistent volumes, and do not run reset or
  uninstall steps.
