# Changelog

English | [繁體中文](CHANGELOG.zh-TW.md)

All notable changes to NomoSmart are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). Dates are release dates in Taipei time.

How to upgrade between versions, including database migration targets, is in
[UPGRADING.md](UPGRADING.md). Each version's GitHub Release also lists its package,
image digests and known limitations.

## [Unreleased]

### Added

- `NOMOSMART_DEPENDENCY_TIMEOUT_SECONDS` (default 30, 10–300): how long one operation waits for PostgreSQL
  (connecting), Redis, S3, OpenSearch or Neo4j.
- The service log names the connected software and the cause when an operation with it fails (`dependency_failed`).

### Changed

- When Neo4j is unavailable, graph pages and publishing answer 503 within that time (0.6.7: 15 seconds), and a graph
  synchronization ends as failed; Retry completes it when Neo4j is back.
- A graph that cannot be shown says so in one short sentence.

## [0.6.7]

Database migration target: **095** (new migration V095, which only adds an index). Three answers change for programs
that call NomoSmart: the titles of Integration API citations, how a reply without an answer starts, and what
`/api/v1/ready/serving` checks. Read the 0.6.7 notes in [UPGRADING.md](UPGRADING.md) before upgrading.

### Added

- Batch validation history: project chat and document chat list your own earlier batches with their totals. Each one can
  be opened, downloaded and run again with the same questions after a confirmation; the earlier results are kept. Two
  batches can be compared, with the questions that got better or worse listed separately.
- Reports: "Questions that need knowledge" lists questions without an answer or whose answer was marked as needing
  revision, with how often they were asked. Project owners see their projects, and people who may read system-wide
  reports see all of them. "Ask again" opens the project's chat with the question filled in.
- Project chat and document chat: search earlier conversations by title or question.
- Knowledge extraction: search the chunks of a document by number, title, text or tag.
- API: the report topic `unanswered_questions` with `askable_project_ids`; the optional `q` of
  `GET /api/v1/projects/{project_id}/chat/conversations`; `status_counts` and `rerun_of_run_id` (optional when
  creating one) on validation runs and `no_answer` on their items; `reviewer_name` on review records; and `GET /api/v1/projects/{project_id}/documents/pipelines`, which reads the progress of up to 200 pipelines at
  once.

### Changed

- **Integration API:** the `title` of a `url_citation` is now the name of the cited document. Before, it was the first
  24 characters of the cited text, which is still the `title` in `nomosmart:citation`. Several citations of one document
  have the same title.
- **Readiness:** `/api/v1/ready/serving` no longer includes `neo4j`. When Neo4j stops, sign-in, questions and imports
  keep working, and Kubernetes keeps the Backend Pods in service. Graph views and publishing answer 503 within 15
  seconds until Neo4j is back, also when names are looked up slowly. A graph synchronization that waits for Neo4j no
  longer holds up publishing and uploads in its project. `/api/v1/ready` keeps the full check. Each check of both takes
  at most 5 seconds.
- Reports: the no-answer rate counts unanswered questions in Traditional Chinese and in English, and every report uses
  the same definition. Answers marked as needing revision no longer count as unanswered in the overview.
- Reports and home page: the share of answers with citations counts only answers that really contain a citation, so it
  can be lower than before, also for past periods.
- Reports: the date range follows the time zone of the browser, and the CSV states the time zone of its start and end.
- Updating a document: after choosing a file you confirm its name and the new version number before the version is
  created.
- Answers: when the documents do not answer a question, the reply normally starts with "無法確認" for a question in
  Chinese, or with "This cannot be confirmed" for any other language, so that reports and batch validation recognize
  it. This includes replies of the Integration API; `nomosmart:answer_status` is unchanged. Replies follow the
  language of the question more closely when the documents are in another language.
- Serving status: pages of the serving status show the state recorded at the last graph synchronization instead of
  comparing with Neo4j on every read. Graph views still compare.
- Compose: the edge looks up Backend and Frontend again every 2 seconds and follows a replaced container without a
  restart. A custom `EDGE_IMAGE` must be based on the official nginx image, version 1.27.3 or later.
- Large installations: publishing, graph synchronization and graph views no longer slow down with the number of
  documents in the whole system, and the import page reads the progress of its documents in one request.
- Database: migration V095 adds an index for the serving status. It is built without blocking writes, and no data is
  changed.

### Fixed

- Release package: the Helm chart now contains the template of the CloudNativePG connection pooler, so
  `postgresql.pooler.enabled=true` creates it. The 0.6.5 and 0.6.6 packages lack this template.
- Installer: when a check fails, `detail` names the cause instead of only `Traceback`.
- Upgrade notes: how to stop and start the application under Helm.
- Editing document content: the text you typed stays when saving fails.
- Import: uploading a PDF completes while other documents of the project are being processed. After referencing one
  document, the new document opens and its progress keeps updating.
- Batch validation: a CSV uploaded from a document uses its expected answers, keywords, categories and priorities. A
  batch that was run again is compared with its original batch when you reopen it. The preview lists the questions in
  the order they are asked, and the question scope is shown in the history and before running a batch again. A
  running batch can be stopped, and a finished batch that you reopen can retry only its failed questions; a stopped
  batch is run again as a whole. A CSV with text right after a closing quote, or a row with more fields than the
  header, is refused with an explanation.
- Documents: before you deactivate or delete a document, or switch its active version, the projects that use it are
  listed.
- Knowledge extraction: a document without chunks stays at its station until a chunk is created, and the content
  checklist finds the chosen table or image in the reading view and in the Markdown view.
- Integration API keys: a new key is hidden until you show it, and the dialog asks for confirmation before it closes.
- Review: returned and published documents show the right status, and after a reassignment the record names the person
  who decided. Priority and source type are filtered with lists. The publishing time is shown, and the CSV of the
  validation conversations names the cited documents.
- Prompts: text longer than 8,000 characters stays in the field with an explanation instead of being cut off.
- Chat: "Needs revision" opens with the saved suggestion, and a question that is too long stays in the field with an
  explanation of the limit.
- Service status: recent errors list only operations that failed.
- Phone layouts, keyboard use and several messages.
- Authentication guide: the format of employee numbers in the directory.

### Dependencies

- Backend image (amd64): Ubuntu packages come from the 2026-12-30 snapshot (`UBUNTU_SNAPSHOT=20261230T040000Z`).

## [0.6.6]

Database migration target: **094** (new migration V094). The Integration API has incompatible changes: read the first
entry below before upgrading an application that calls it. Read the 0.6.6 notes in [UPGRADING.md](UPGRADING.md) for the
backup the migration needs and for rolling back.

### Changed

- **Integration API (incompatible):** `POST /api/public/v1/responses` always searches every active document of the
  project that is ready for questions. A request with a non-null `nomosmart:scope` answers
  `400 unsupported_parameter` without calling a model. The response fields `nomosmart:selected_document_ids` and
  `nomosmart:selected_document_version_ids` are removed; the new field `nomosmart:referenced_documents` lists the
  documents the answer cites (`document_id`, `document_version_id` and the document name as `title`), each once, and
  is empty when nothing is cited. When streaming, it is filled in `response.completed`. To separate content, use
  different projects and grant each API key only its own.
- Project chat: a question in a project searches every active document that is ready at that moment, and the document
  selection is gone. Chat opened from one document asks only that document. Earlier conversations that list two or
  more documents can be read and exported but not continued; start a new conversation to keep asking.
- Batch validation: the CSV template no longer has the `selected_document_ids` column. In a project chat, a file with
  values in that column is refused with the row numbers; an empty column still works.
- API (questions and validation): `nomosmart:scope.document_version_ids` of `POST /api/v1/responses` and
  `selected_document_version_ids` of a validation run are optional. Without them the whole project is searched and the
  response lists no version ids; the new field `document_scope` says `all` or `selected`. More than one document answers
  `422 retrieval_scope_too_large`, and a question that changes the scope of its conversation answers
  `409 conversation_scope_locked`.
- Import page: documents load 50 at a time with "Load more", and can be searched by name and filtered by state. The
  counts cover the whole project. Sorting offers last updated and name; sorting by status and by progress is removed,
  and search no longer matches the source or the owner.
- References: the target document of a reference is found by typing its name, also with the keyboard.
- API (documents): `GET /api/v1/projects/{project_id}/documents` returns at most the 1,000 most recently updated
  documents; when there are more, the `X-Next-Cursor` header continues at `documents/page`. `documents/page` accepts
  `q`, `state`, `sort` and repeated `document_id`, and the new `documents/summary` returns the counts per state.
- API (serving status): `GET /api/v1/projects/{project_id}/serving-status` without `limit` returns at most 1,000
  documents and adds `next_cursor` when there are more. The summary still covers the whole project.
- Database: migration V094 clears the document lists that earlier Integration API question records stored. Questions,
  answers, citations and every other field stay as they are.

### Fixed

- The header and the settings of a project show its number of documents instead of 0.
- Large projects: the project chat, the import page and reference assignment no longer read every document of the
  project when they open.

### Dependencies

- Backend image (amd64): Ubuntu packages come from the 2026-12-24 snapshot (`UBUNTU_SNAPSHOT=20261224T040000Z`), with
  glibc 2.39-0ubuntu8.14.

## [0.6.5]

Database migration target: **093** (new migrations V077 to V093). Read the 0.6.5 notes in
[UPGRADING.md](UPGRADING.md) for the space and time the migrations need, the search index rebuild, the new and
removed settings, the two-step Helm upgrade and rolling back.

### Changed

- Search: search indexes use a new layout. Vectors are kept at half precision (faiss fp16), each document's stored
  source keeps a checksum instead of the vector and no longer carries four display copies of the chunk text, and
  each Embedding Profile has one shared staging index instead of one per document version. After the upgrade the
  Worker rebuilds the existing indexes in the new layout from the vectors PostgreSQL keeps, without calling a model,
  and switches each profile when its new index is complete; search keeps working meanwhile. Scores can differ
  slightly at half precision.
- Search: the new setting `OPENSEARCH_INDEX_SHARDS` (1–1024, default 1) sets the primary shards of each new search
  index; an index keeps its shard count once created. The new setting `OPENSEARCH_INDEX_REPLICAS` (`auto` or 0–9,
  default `auto`) sets the replicas of new and existing indexes: `auto` uses 0 on one data node and 1 on two or
  more. A bundled single-node OpenSearch returns to green.
- Search: vector search applies the project, index scope and version conditions inside the k-NN search, so it
  returns the nearest chunks among those the question may use; with many projects in one index, results are more
  complete. Vector and keyword search go out in one request, question classification runs alongside the main search,
  and the vectors of all sub-questions come from one request per Embedding Profile.
- Search: the published index holds only the live version of each active document. Publishing, switching the live
  version, deactivating, deleting and restoring a document update it after the change is saved. Answers are
  unchanged.
- Questions: in a scope of more than 300 documents, question routing first takes the documents the question names in
  《》, 「」, 〈〉 or quotation marks, then the most similar names, from the new search index
  `{OPENSEARCH_INDEX_PREFIX}-document-titles`, which the Worker keeps up to date. Chunk reference name matching
  reads the same index; its rules are unchanged. Scopes of up to 300 documents are unchanged.
- Questions: answering no longer holds a database connection while it waits for a model. The conversation lock moves
  to Redis: a second request in the same conversation still answers `409 conversation_busy`, and when Redis cannot
  be reached a question answers `503 conversation_lock_unavailable` without calling a model. The new setting
  `NOMOSMART_API_THREADS` (1–1000, default 40) sets the request threads of each backend process.
- Embedding model change: changing the Embedding model of a project or of the system first estimates the rebuild in
  the background. `POST /api/v1/projects/model-change-impact` and `POST /api/v1/system/embedding-changes/impact` add
  `embedding_rebuild.estimate_job` and return `estimate: null` until the estimate is ready. The consent sent to
  `PUT /api/v1/projects/{id}` and `POST /api/v1/system/embedding-changes` must carry its `estimate_id`; the new
  errors are `422 embedding_rebuild_estimate_required`, `409 embedding_rebuild_estimate_not_ready` and
  `409 embedding_rebuild_estimate_stale`. The confirmation dialog shows the estimate's progress before consent.
- Embedding model change: during a rebuild the project keeps answering questions and taking feedback, with the old
  vectors until the switch and the new ones after it; other changes still answer
  `409 project_embedding_rebuild_running`. The switch is one step, and the new vectors are filled in afterwards in
  batches; rebuild records add `phase`, `filled_chunks` and `total_chunks`. When a rebuild fails, the project
  returns to its model and keeps the new vectors already built, and a later change to the same model reuses them
  without calling the model again.
- Knowledge graph: the project graph loads one layer at a time. `GET /api/v1/projects/{id}/graph` returns the
  project and its live documents, or up to 20 `DocumentGroup` nodes when there are more than 50. `graph/neighbors`
  returns the next layer of a project or group, or a document's version graph with its links to other documents
  (`node_limit` up to 500); chunk, tag and version ids answer `404 graph_node_not_found`. `graph/paths` accepts only
  two document nodes. `total_node_count`, `total_edge_count` and `node_type_counts` count the whole published graph
  exactly. The graph page opens each layer as you zoom in, with a path bar to go back.
- Knowledge graph: publishing, switching versions, renaming, deleting and restoring documents rewrite only the
  reference links of the documents involved.
- Reports: system-wide `/reports/summary` and `/reports/export.csv` without dates cover the last 30 days, and a
  system-wide range longer than 366 days answers `422 report_date_range_too_long`; the reports page says so before
  sending. The summary and approval statistics stop after `NOMOSMART_REPORT_QUERY_TIMEOUT_SECONDS` (5–300, default
  30) with `503 report_query_timeout`. A report summary is reused for 30 seconds, so changes made by other server
  processes appear within 30 seconds.
- API: `GET /api/v1/projects/{project_id}/serving-status` computes its summary from stored records. Without `cursor`
  and `limit`, each document's `graph_node_count` and `graph_edge_count` are `null`; a paged request still compares
  its page with the graph store.
- Documents: the new setting `NOMOSMART_DOCUMENT_MAX_TEXT_TOKENS` (1,000–10,000,000, default 290,000) limits the
  text of one document. A longer document stops at the end of station 1 with `document_text_too_large`, and saving a
  longer full text answers `413 document_text_too_large`; the message suggests splitting the document.
- Documents: the deployment upload ceiling (`NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB`, `MAX_UPLOAD_SIZE_MB`) defaults
  to 45 MB instead of 100 MB. The upload limit on the settings page defaults to 20 MB and can be raised up to the
  ceiling without redeploying; a value still at the old default of 100 becomes 20, and a value an administrator
  chose is kept.
- Archive: the cleanup after archiving a project runs in groups of up to 200 documents, and a retry continues with
  what is left. Objects outside the project's own storage path, such as source files used by reference, are no
  longer deleted by that project's cleanup. The API is unchanged.
- Maintenance: the soft-deleted residue cleanup and the graph and index residue checks read reference tables that
  the database keeps up to date instead of reading every chunk and history record. A cleanup planned before the upgrade
  answers `soft_residue_reference_changed` and must be planned again.
- Performance: background work starts right after the API saves a change instead of at the next scheduler tick, the
  Worker takes one task at a time, large documents are written to search with a single refresh at the end, streaming
  answers reuse model connections, and project lists add up recorded chunk counts. Results are unchanged.
- Interface: pages download less font data and make fewer requests, and switching the language no longer checks the
  sign-in again. The system prompt editor, the System Management dialogs, the one-time API key window, the content
  editor and the draft restore prompt keep focus inside while open and return it when closed. System Management →
  Roles → LDAP groups shows 50 groups per page (20, 50 or 100) and searches by name or path.
- Compose: container logs keep at most `COMPOSE_LOG_MAX_FILES` files of `COMPOSE_LOG_MAX_SIZE` (default 5 × `10m`).
  The Backend runs `BACKEND_WORKERS` API processes (default 2). Health checks probe every 2 seconds while services
  start, which needs Docker Engine 25 or later. Memory limits default to Frontend `320m`, Backend `1792m`, Worker
  `2240m` and Beat `320m`.
- Compose: OpenSearch starts with the plugins in its image and downloads nothing. The edge serves HTTPS over HTTP/2,
  reuses its connections to Frontend and Backend, and does not start when `FRONTEND_EDGE_UPSTREAM` or
  `BACKEND_EDGE_UPSTREAM` is not an `http://host[:port]` address. The Compose file passes only the settings whose
  value differs from the application default; set other values in `deploy/docker/nomosmart.env`.
- Compose: PostgreSQL reads `shared_buffers`, `max_connections`, `effective_cache_size`, `work_mem`,
  `maintenance_work_mem`, `max_wal_size`, `random_page_cost`, `autovacuum_max_workers`,
  `autovacuum_vacuum_cost_limit` and `max_parallel_workers_per_gather` from the matching `POSTGRES_<NAME>` settings,
  which default to PostgreSQL's own values.
- Settings: `CELERY_BROKER_URL` is optional and defaults to `REDIS_URL`.
- Helm: `ingress.profile` selects `ingress-nginx` (default, unchanged) or `generic`, which adds no
  `nginx.ingress.kubernetes.io/*` annotations, so the chart works behind any Ingress controller. `gatewayApi` adds
  Gateway API HTTPRoutes (`gateway.networking.k8s.io/v1`) attached to a Gateway you run. Outside the operational
  phase both need `bootstrap.onboardingAllowlistEnforcedBy: controller`, with the onboarding allowlist set on your
  controller or Gateway.
- Helm: `postgresql.parameters` sets PostgreSQL parameters of the bundled server, and `postgresql.pooler` adds a
  CloudNativePG PgBouncer pooler in transaction mode; the application connects through it and migrations stay
  direct. New settings `NOMOSMART_DB_POOLER_MODE` (`none` or `transaction`) and `NOMOSMART_DATABASE_DIRECT_URL`.
  `values-prod.yaml` turns the pooler on and sizes PostgreSQL for a node with 256 GB of memory and 32 cores, and
  `values-opensearch-large.example.yaml` shows a larger OpenSearch.
- Helm: memory limits default to Frontend 320Mi, Backend 768Mi and Worker 2240Mi. The OpenSearch S3 repository
  plugin is installed only when `opensearch.snapshot.enabled=true`.
- Database: migrations V077 to V093 move each version's layout and full text to their own table and drop the JSON
  copies, store embedding vectors as float32 bytes, record citation counts, first publication times and graph
  counts, and add indexes and autovacuum settings for the largest tables. API responses are unchanged.
- Local ingress tool: the Traefik controller that `deploy/local/prepare-ingress.py` generates no longer checks for
  new versions or sends usage statistics.

### Removed

- The Celery result backend: the setting `CELERY_RESULT_BACKEND`, the Compose secret files `celery_result_backend`
  and `celery_broker_url`, the Helm secret key `CELERY_RESULT_BACKEND`, and `celery_result_backend` in the readiness
  details. Values that are still set are ignored.
- Compose: the `opensearch-plugin-init` service, the `opensearch_plugins` volume and the settings
  `OPENSEARCH_REPOSITORY_S3_URL` and `OPENSEARCH_REPOSITORY_S3_SHA256`.
- Database: the unused tables `revoked_auth_tokens` and `identity_reauth_flows`.

### Fixed

- Upgrade guide and deployment guide: an image-only Helm upgrade that skips a needed migration keeps the old
  Backend, Frontend and Worker serving, but the default standalone Beat stops until the migration has run. The
  guides previously said the old Beat keeps running.
- Sign-in: opening the application in a browser that has never signed in goes to the login page without the "Your
  session has expired" notice. The notice still appears when an existing session has ended.
- Processing: when two documents build vectors for a new Embedding model at the same time, both finish. Before, one
  of them could fail with `document_processing_unexpected_error`.
- Helm: in CloudNativePG mode, `helm install --wait` and `helm upgrade --wait` with Helm 4 finish. The chart's
  PostgreSQL PodDisruptionBudget is now named `<fullname>-postgresql-availability`; before, CloudNativePG removed
  it and the wait ran until its timeout. It counts only the PostgreSQL instances, so node maintenance keeps the
  configured number of PostgreSQL instances running when the connection pool is enabled.
- Helm: a first CloudNativePG install with `--wait --wait-for-jobs` finishes when the migration Job starts before
  CloudNativePG has created the database role; `migration.backoffLimit` now defaults to 6 (was 1).

### Dependencies

- Backend image (amd64): Ubuntu packages come from the 2026-12-20 snapshot (`UBUNTU_SNAPSHOT=20261220T040000Z`),
  which includes tar 1.35+dfsg-3ubuntu0.5 and login/passwd 1:4.13+dfsg1-4ubuntu3.4.
- Frontend image: semver 7.8.6 inside sharp (was 7.8.5); Alpine busybox, busybox-binsh and ssl_client 1.37.0-r35
  (was 1.37.0-r32).
- Compose edge: nginx 1.28.3 (was 1.27.5).
- Helm: the optional PostgreSQL pooler uses PgBouncer 1.25.1 (`ghcr.io/cloudnative-pg/pgbouncer`).

## [0.6.4]

Database migration target: **076** (new migration V076). Read the 0.6.4 notes in [UPGRADING.md](UPGRADING.md) for
the new migration target, the two-step Helm upgrade and rolling back.

### Changed

- Sign-in: the login page says when the sign-in service cannot be reached, offers a Retry button, and tells a failed
  sign-in caused by the service or by too many attempts apart from wrong credentials.
- API: a session that ended because its account was disabled answers `403 user_disabled` instead of
  `401 session_expired` while the account stays disabled, and `GET /api/v1/auth/session` adds the field `reason`
  (`"account_unavailable"` or `null`). The other session responses are unchanged.
- Images: the Backend and Frontend images set the permissions of their application files during the build, so
  images built from a checkout with restrictive file permissions start normally.
- Helm: the Worker keeps its liveness file in the subdirectory `heartbeat` of `worker.heartbeatDirectory`
  (default `/run/nomosmart-worker/heartbeat`), which the Worker creates with mode 0700. Compose and the image default
  are unchanged.
- API: `GET /api/v1/document-reference-events/impacted-projects` lists only the target projects the caller can
  access. The response format is unchanged.

### Removed

- Frontend: the unused routes `/api/auth/login-recovery`, `/api/auth/callback-error`, `/api/auth/logout` and
  `/api/auth/continue`. Sign-in and sign-out run on the backend. The earlier callback URL `/auth/callback` still returns
  to the login page with the sign-in failure notice.
- Frontend: the settings `FRONTEND_OIDC_ISSUER_URL`, `FRONTEND_OIDC_INTERNAL_ISSUER_URL`, `FRONTEND_OIDC_CLIENT_ID`,
  `FRONTEND_OIDC_AUDIENCE` and `NEXT_PUBLIC_OIDC_*` are no longer read, and the page's runtime configuration no longer
  contains OIDC fields. OIDC sign-in is configured in the identity settings, as before. Values that are still set have
  no effect and can be deleted; in Helm, such values under `frontend.env` are now written to the ConfigMap like other
  frontend settings.

### Fixed

- Sign-in: when an administrator, a directory synchronization or the end of emergency access disables an account,
  the person's open pages now go to the login page with the notice that the account is disabled or not
  synchronized, instead of "session expired". Signing in with the right password to such an account shows the same
  notice instead of the credentials message.
- Frontend: when a session expires, unsent changes to the OCR output token limits in the system parameters are
  kept with the other unsent fields and can be restored after signing in again.
- Frontend (mobile and accessibility): notifications stay above the bottom tab bar at 768px and below; the password
  toggle and the emergency sign-in link are larger touch targets on mobile; the projects page tabs and the document
  detail tabs on mobile support the arrow, Home and End keys; the time and status of unread notifications have
  higher contrast.

### Dependencies

- Backend image (amd64): Ubuntu packages come from the 2026-12-09 snapshot, including libexpat1 2.6.1-2ubuntu0.9 and
  libzstd1 1.5.5+dfsg2-2ubuntu0.1.

## [0.6.3]

Database migration target: **075** (no new migration). Read the 0.6.3 notes in [UPGRADING.md](UPGRADING.md) for
the Worker and Beat start check and the Worker heartbeat directory.

### Changed

- Worker and Beat Pods in Helm start only after the database reaches the release's migration target, the same check
  the Backend runs before starting. When only the image changes and no migration runs, the new Pods wait and then
  stop with `database_migration_target_missing`; the previous Worker and Beat keep running.
- The Worker liveness file moved to a directory of its own, `/run/nomosmart-worker` by default. Compose mounts a small
  tmpfs there for the Worker, and Helm adds a memory `emptyDir` at the new value `worker.heartbeatDirectory`. The probe
  commands are unchanged, and the image creates the default directory, so a deployment that has not yet updated its
  Compose file or chart keeps working with the new image unless its root filesystem is read-only. Set `NOMOSMART_WORKER_HEARTBEAT_DIR` to use another path.
- The upgrade guide describes the two-step Helm upgrade for deployments created by the protocol installer when the
  target adds migrations, and what a rollback that restores only the database leaves in the search index, object
  storage and graph.

### Fixed

- Deleting objects in S3 refuses a delete result that contains XML document type or entity declarations and reports
  the batch as failed instead of reading it.
- In the import dialog, the Clear all button keeps "Clear all" in the name read by screen readers when one file is
  selected, matching the visible label.

## [0.6.2]

Database migration target: **075** (new migration V075). Read the 0.6.2 notes in [UPGRADING.md](UPGRADING.md)
for the migration, the removed settings and Helm values, and the deployment changes.

### Added

- API: `GET /api/v1/ready/serving` checks the same services as `GET /api/v1/ready` except the Worker heartbeat and
  answers 200 or 503 in the same format. The Helm Backend readiness probe uses it, so the API keeps serving while a
  Worker is stuck. `GET /api/v1/ready` is unchanged.
- Answer citations in the chat test, submissions, approvals, conversation history and validation items carry
  `document_title`, the document's current name, and the citation preview shows it instead of the document ID.
  Citations of the external `/v1/responses` and the public question API are unchanged.
- API: `GET /api/v1/users` (system scope) accepts `directory_source_id` to search the people of one directory source,
  and `GET /api/v1/approvals/my-submissions` accepts `latest_only` to return only each document's latest submission.
- Approval and publishing notifications name the document and version, for example "Employee handbook" v1.2 is
  waiting for manager approval. Their `action_payload` adds `document_title` and `version_label`; existing keys are
  unchanged, and older notifications read "A document version …".
- Helm values `neo4j.heap.initialSize` / `neo4j.heap.maxSize` (default 512m) and `postgresql.operator.podLabels`.

### Changed

- NomoSmart pages can no longer be shown inside another site's frame (`frame-ancestors 'none'`,
  `X-Frame-Options: DENY`), and browsers use the content type each response declares (`nosniff`).
- Sign-in limits (normal and emergency sign-in) count attempts per account name, up to
  `AUTH_LOGIN_ATTEMPTS_PER_MINUTE`, and no longer per source address or for the whole site. When one account name
  reaches the limit, other account names sign in as usual.
- People search in System Management is open to members with People view, or with both view and edit of the
  Identity or Project settings area. Only People view shows roles. A failed search in project settings now says
  the search failed instead of showing that nobody was found.
- Users whose account has no access are taken to `/access-denied`, which shows only "You do not have access" and
  "Contact your system administrator." It no longer shows the account name or any buttons; after access is
  granted, reloading the page opens the home page.
- The validation run list (`GET /projects/{project_id}/chat/validation-runs`) returns each run's state and
  `scenario_summary` with an empty `items`; questions are read from `/items`. Reading another member's validation
  run through the project routes answers 404 `validation_run_not_found` unless the caller is the project Owner.
- Every failed emergency sign-in is recorded in the audit log as `auth.emergency.failed`.
- Streaming answers, connection tests and PDF recognition use the deployment's proxy settings (`HTTP_PROXY`,
  `HTTPS_PROXY`, `NO_PROXY`), like non-streamed model calls.
- Server-side frontend requests always reach the Backend through `BACKEND_INTERNAL_API_BASE_URL` (default
  `http://127.0.0.1:8000/api/v1`). Compose and Helm already set it.
- Responses kept for `Idempotency-Key` replays are stored encrypted with the application key. A replay returns the
  same status and body as before; records written before the upgrade replay until they expire (24 hours by default).
- Migration V075 adds lookup indexes for chunks, embedding vectors, approval tasks, review records, data sync runs,
  model usage and tags, and removes a duplicate embedding vector index. Query results are unchanged.
- Deployment initialization (`bootstrap ensure`) creates unique constraints on the `id` of knowledge graph nodes and
  indexes on `project_id` and `document_version_id`. A node type that already has duplicate ids gets a plain index,
  and its `graph_schema` output lists up to 20 of them; no node is changed. A failure in this step does not stop the
  deployment.
- The emergency account is named `nomosmart-emergency` in Compose, the application default and the installation
  package. The installation handoff no longer prints a temporary emergency password.
- Images: the Backend image carries precompiled Python bytecode, so processes start without compiling. System
  packages come from a fixed-date Ubuntu snapshot (Backend) and the updated Node Alpine base image (Frontend).
- The Worker probe in Compose and Helm reads a heartbeat file the Worker updates about every 2 seconds
  (`python3 -m app.worker_heartbeat --max-age 60`) instead of starting a Celery client. The Compose Backend health
  check calls `/api/v1/ready` with Python.
- Readiness checks reuse their PostgreSQL and Neo4j connections, and each external check stops after 2 seconds,
  within the Helm probe timeout. With standalone Redis the readiness detail reads `standalone_ready` or
  `standalone_not_ready`.
- Helm: bundled PostgreSQL connections verify the server certificate (`sslmode=verify-full`) also without the
  operator. Deployments with HPA leave `replicas` to the autoscaler; `persistence.enabled=false` gives OpenSearch
  and Neo4j an `emptyDir`; the main ServiceAccount no longer mounts a token automatically; every init container has
  resources; the Frontend Pod waits for the Backend with the Frontend image.
- Helm: installing directly with Helm names the deployment record `<release>-<appVersion>`, so a configuration-only
  `helm upgrade` keeps it. Redis HA replicas use the current Secret password after every restart. The backup bucket
  Job uses the backup endpoint, CA and bucket with external RustFS or S3. The CloudNativePG NetworkPolicy uses
  `postgresql.operator.namespace` and `postgresql.operator.podLabels`. `helm install` and `helm upgrade` show the
  installation notes.
- Document content updates, archive previews, chunk deletion, "Mark all read", the API key list, knowledge graph
  checks, LDAP/AD snapshots and permission checks read data in fewer queries. OpenSearch and S3 connections are
  reused, and archive cleanup deletes S3 objects in batches of up to 1,000. Results are unchanged.
- The home page reads returned submissions in one request. The import page updates only running flows, the chat
  test and graph views load when opened, background browser tabs stop polling until they are shown again, and pages
  load only the current language.
- Interface: buttons, links and inputs are at least 44 px high on screens up to 768 px; text is at least 12 px;
  icons, corner radii, panels and destructive buttons follow one style. English text uses sentence case and the
  singular for one item, with English punctuation. Chinese text uses one set of terms for approvals, project owners
  and the chat test.
- Approval lists, approval details and the home page name the document, project, version and submitter instead of
  ID prefixes, and show "Document name not available" or "Name not available" when a value is missing.
- The submit page shows separately that it is loading, that loading failed, why the version cannot be submitted
  yet, or that it can be submitted. Statuses, processing steps, document sources and report alert types show their
  names instead of API codes.

### Removed

- Settings `AUTH_INGRESS_ATTEMPTS_PER_MINUTE`, `OIDC_JWKS_URL` and `OIDC_AUDIENCE`, which only the removed former
  JWT check and site-wide sign-in limit read. Existing files that still set them keep working.
- Helm values that no template read: `*.persistence.retain`, `postgresql.external.port`,
  `frontend.env.NEXT_PUBLIC_APP_ORIGIN` and `frontend.env.FRONTEND_APP_ORIGIN` (both come from
  `global.publicOrigin`), `postgresql.operator.deploymentName`, `postgresql.cluster.minSyncReplicas` and
  `maxSyncReplicas`, `bootstrap.breakGlassPasswordKey`, `opensearch.cluster.shardReplicas`, `auth.serviceUsername`
  and `auth.servicePasswordSecretKey` of OpenSearch and Neo4j, and `ingress.adminAnnotations`. Values files that
  still set them keep working.
- `curl` and `libpq5` from the Backend image, and the `openssl` command from the Frontend image.

### Fixed

- After saving a role, member, mapping, model, prompt, API key or identity settings in System Management, the page
  no longer reports that it could not refresh when a newer read of the same area replaced the refresh.
- Opening a project page without access shows only the permission message, without project tabs, statistics,
  "Start chat" or document errors.
- Reports: every manual Query reloads the approval statistics, also with unchanged filters; the header shows
  loading only while a query runs and says when the report cannot be shown. The model usage filter lists every model
  type, ratio trends show percentages, dates and times follow the interface language and time zone, and on screens
  up to 640 px tables scroll to every column.
- Approval details (`GET /approvals/{id}`) fill the project name, document title, version and submitter name and
  email, like the approval list.
- LDAP/AD group sync skips group members outside the sync scope, such as computers, contacts or filtered groups,
  instead of stopping with `directory_nested_group_missing`.
- `POST /api/v1/system/project-settings/batch` saves the other projects when one project fails with a database
  error; that project is reported as `project_settings_write_failed`.
- Revoking an API key that is already revoked returns its current state and keeps the first revocation's time,
  person and reason.
- Assigning a member to a project role template while the template is being deleted waits for the deletion, so no
  member points to a deleted template.
- "Sync now" is shown only to members who may sync; data service sync progress continues until the sync ends and
  shows read errors; identity sync on the Users page shows its result.
- Adding several members at once keeps only the members that failed, with their reasons, and a retry no longer
  sends members already added.
- The one-time API key window closes only with its close button and reports when copying fails. The archive
  confirmation shows only the selected project's figures.
- Approval detail CSV exports include the suggested changes, a localized citation header and dates with times.
- Saving tags that fails keeps the input. Invalid data service headers JSON is refused before sending, and clearing
  "Verify TLS certificate" for S3 sends false.
- After creating a project, "Add project" keeps the default OCR model. The prompt "Saved" message stays until the
  next edit. A failed graph node expansion shows an error. The reference panel shows loading after a version switch.
- Restoring a session draft keeps empty number fields empty. Original file downloads work in Safari.
- Download CSV and rating in the document chat test show an error when they fail.
- A new model's API key field explains that it is optional and that a secret reference can be used instead.
- On screens up to 640 px, dialog footer buttons wrap and show their full text. The version update file picker is
  reached through its visible "Choose update file" button.
- The API guide now says that the fixed reply when no sources are found follows the language of the question.

## [0.6.1]

Database migration target: **074** (no new migrations). Read the 0.6.1 notes in [UPGRADING.md](UPGRADING.md)
for the settings that were removed and the new optional settings.

### Added

- Settings `NOMOSMART_PROVIDER_RETRY_MAX_ATTEMPTS` (0–10, default 0) and `NOMOSMART_PROVIDER_RETRY_MAX_WAIT_SECONDS`
  (1–120, default 30): Tagging, Embedding builds and OCR can wait and send again when the provider answers 429, 503
  or 529. Tagging, OCR and Embedding models can set their own values, which take precedence.
  Chat is unchanged. With the default nothing is retried.
- Setting `NOMOSMART_TAGGING_MAX_CONCURRENCY` (1–16, default 1): the processing auto-tag step can send several
  Tagging Model calls at once. With the default it asks one at a time as before; tag results are the same either way.
- API: `GET /projects/{project_id}/chat/validation-runs/{run_id}?view=progress` returns the run's state
  and each question's id and status without the answers, and
  `GET /projects/{project_id}/chat/validation-runs/{run_id}/items?item_ids=…` returns up to 50 chosen
  questions in full. A run read without `view` is unchanged.

### Changed

- Editing a document's full text follows the member's project role template: a member whose template does
  not include "Edit chunks and tags" can no longer edit the full text. Project Owners hold every permission in
  their project and can edit the full text, also when their member role is Viewer; members with the built-in
  Editor template keep this ability.
- Saving identity settings checks the directory user and group filters: each must be an LDAP filter in
  parentheses, at most 2,048 bytes, for example `(objectClass=inetOrgPerson)`. The settings page names the
  filter to fix. Settings already in use keep working.
- Helm: `imagePullSecrets`, `nodeSelector` and `tolerations` now apply to every Pod, including bundled data
  services and jobs. `podAnnotations` and `affinity` apply to the application Deployments and jobs; when
  HA is on, each component keeps its own HA affinity.
- The validation page reads a running batch through the progress view and reloads only the questions whose
  status changed.
- Streaming answers and report CSV downloads no longer pause other requests on the same server process while
  they save results. Auto tagging no longer blocks other edits in the project while the Tagging model answers,
  and the processing step writes tags in fewer database operations. Tag results are unchanged.
- The knowledge graph pages and the publication status use a single database connection per request. Graph
  synchronization writes nodes and relationships in batches and reuses the shared Neo4j connection pool, so
  large documents publish faster. The graph and its checks are unchanged.
- The knowledge graph pages remember a document version whose graph was checked in the last 60 seconds and
  skip checking it again. A change to the document's content or tags is checked at once; a change made only in
  the graph store is reported within 60 seconds.
- Document lists, knowledge and review details, review lists, the review summary, the reference source list and
  report rankings and exports read related data in a fixed number of database queries instead of one or more per
  row, so they stay fast as projects grow. Their content and order are unchanged.
- Answering a question reads less data: search results carry only the identifiers of the matching chunks,
  only those chunks are loaded, and a question on a document in review checks the document's search data once.
  Answers and citations are unchanged.
- The emergency access status in System Management → Identity shows the alert route evidence as configured
  only when `BREAK_GLASS_ALERTING_EVIDENCE` names an alert route. When it is empty or still a `CHANGE_ME`
  placeholder, the status shows that action is needed.
- HTTP data sources and their connection tests treat the shared address range `100.64.0.0/10` (also written
  as an IPv4-mapped IPv6 address) like other private addresses: it is refused unless the range is listed in
  `HTTP_SOURCE_ALLOWED_CIDRS` or the host in `HTTP_SOURCE_ALLOWED_HOSTS`.
- Rotating the application key also handles redacted Public API records. After a rotation, feedback can no
  longer be sent for responses older than the content retention period.

### Removed

- Settings that no part of NomoSmart read: `APP_HOST`, `APP_PORT`, `S3_PATH_STYLE_ACCESS`,
  `OIDC_DISCOVERY_URL`, `OIDC_CLIENT_ID`, `OIDC_FRONTEND_CLIENT_ID`, `AUTH_MODE`, `AUTH_DISPLAY_NAME`,
  `AUTH_ACTIVITY_INTERVAL_SECONDS`, `BREAK_GLASS_USERNAME`, `BREAK_GLASS_SYSTEM_ADMIN_GROUP`,
  `IDENTITY_SYNC_ENABLED`, `IDENTITY_SYNC_SCHEDULE`, `DEFAULT_TIMEZONE` and `STAGING_INDEX_TTL_DAYS`.
  They are gone from the Compose template, Helm values and the installer; existing files that still set
  them keep working.
- `S3_USE_SSL`. The connection to S3 uses TLS according to the `S3_ENDPOINT_URL` scheme; in production the
  endpoint must start with `https://` and `S3_VERIFY_TLS` must be `true`, as before. Existing files that still
  set `S3_USE_SSL` keep working.
- Document and version responses no longer include the internal `storage_bucket` and `storage_key`
  fields. Downloads are unchanged.
- The unused vendored package `anyio 4.14.2+nomosmart.1`; the backend keeps using `4.14.2+nomosmart.2`.

### Fixed

- Editing only the title of a knowledge chunk while its document is at station 2 now saves instead of
  failing.
- Publishing a document version now stops with an error when the search index rejects any of its
  chunks, instead of reporting the version as published.
- Streamed answers from Gemini Chat models authenticate with the model's API key as Google expects.
- Streamed answers from OpenAI Chat models now use the model's configured temperature, like
  non-streamed answers.
- Rerank models and connection tests read the model setting `verify_tls` the same way as Chat and
  Embedding models (for example the text `"false"`). A rerank timeout that is not a number falls back to
  30 seconds.
- Removing a document version's knowledge graph removes only the Tags that version alone used. Tags that
  other versions or other relationships still use are kept.
- The project chat test shows the template category, priority and retrieval method in the interface
  language.
- Large documents are embedded in requests of at most 32 chunks, so they stay within each model
  provider's per-request limit. Model usage shows one entry per request.
- Text in exported CSV files that starts with `=`, `+`, `-` or `@` opens as text in spreadsheet programs:
  the cell starts with a single quote. This applies to conversation, validation, approval, submission and
  report exports; plain numbers are unchanged.
- While a project's embeddings are being rebuilt, archiving the project, publishing a version and switching
  the active version wait until the rebuild ends. A rebuild left queued for an archived project is ended, so
  it no longer holds back embedding model changes in other projects.
- Archiving a project removes its unpublished drafts together with their processing records, and references
  to those drafts are marked unresolved. When removing the vectors a rebuild leaves behind (the old ones after
  success, the new ones after a failure) fails, it is retried automatically.
- Public API retention handles every due record in one run, including rewritten follow-up questions, and
  removes expired replay records.
- Publishing removes the staging search index only after the knowledge graph is updated, so a publish that
  stops at the graph step can be retried. Large documents are written to the search index in batches.
- A data source sync interrupted by a stopped worker is released, so a new sync can start. Deleted
  documents are no longer synchronized.
- S3 objects whose names contain spaces or non-ASCII characters (for example Chinese) can be read, written
  and deleted.
- Connection tests whose timeout setting is not a number use the default timeout instead of failing.
- Validation runs: retried questions show their new answer; failed questions can be retried once the run
  has ended; a run stops when its Chat or Judge model is turned off; progress counts move after each
  question.
- Document chat test: a failed refresh keeps the answers on screen, opening the batch upload window during a
  run does not stop it, and batch upload checks Top K and Top P before sending.
- Model usage keeps every embedding request the provider answered, also when a later request fails.
- "Waiting for manager review" and "Waiting for Owner review" notifications are resolved when the review
  task is approved, rejected or reassigned.

### Dependencies

- Backend image: OpenSSL `3.0.13-0ubuntu3.18`.

## [0.6.0] - 2026-12-04

Database migration target: **074** (V071–V074). Read the 0.6.0 notes in [UPGRADING.md](UPGRADING.md)
before upgrading: after the upgrade only system-admin keeps system management access.

### Added

- **Tagging models.** A new AI model type, Tagging, is used only for automatic tagging. Each project
  chooses its tagging model (required when a project is created), or uses the system default
  Tagging model.
- **Project models and prompts on the project settings page.** Project Owners change the project's
  Chat, Embedding, document recognition and tagging models there, and write project-level Chat and
  Tagging prompts. Other members see them read-only.
- **Confirmation before changing models.** Before saving, a dialog lists what the change affects (for
  example, answers may change, documents and questions go to an outside service, earlier validation
  results should be rerun) and asks the user to confirm. The audit log records the old and new models
  and the confirmation.
- **Prompt preview and trial.** The prompt editors show the full prompt a model receives, layer by
  layer, and can try a draft once against the real model without saving it or writing chat records
  or tags.
- **Rebuilding vectors when the Embedding model changes.** Changing a project's Embedding model now
  rebuilds the vectors of its documents with the new model. Before the change, a dialog shows the
  number of documents, passages and an estimated token count, marked as an estimate; the user must
  agree to the rebuild and to the estimate, and both are recorded in the audit log. While the vectors
  are rebuilt the project is locked for everyone (no editing, no questions) and its pages show the
  progress. If the rebuild fails, the project goes back to its previous Embedding model.
- **Embedding model change page in System Management.** Administrators change one project's Embedding
  model at a time without being a project member, and see the rebuild that is running.

### Changed

- **Project role templates.** System administrators create project role templates under System
  Management → Project roles, choosing which of ten project operations a member may perform (upload,
  update sources, extract, edit chunks and tags, cross-project references, submit for review, manage
  documents, add validation questions, chat test, view the knowledge graph). Project Owners pick a
  template for each member. The built-in Editor and Viewer templates keep today's behavior and can be
  copied; a template in use cannot be deleted, only disabled. Owner governance is unchanged.
- **System management permissions by area.** The single System management permission is split into
  ten areas that match the settings sections (people, identity, AI, documents, question answering,
  project settings, approvals, API keys, general, status), each with its own view, create, edit and
  delete as applicable. A new All-project report scope permission decides who sees every project in
  reports. Settings pages and actions appear only for the areas a role holds.
- **Only system-admin changes permissions.** Only members of system-admin can change the permission
  matrix, and the system-admin role always holds every permission. Other administrators cannot add or
  remove members, map LDAP groups, disable or delete roles, or disable users that hold more than they
  do.
- **After upgrading:** only system-admin keeps system management access. Roles that had System
  management permission keep their other permissions; a system-admin member grants them the areas
  they need again. The audit log entry `migration.chg513.system_management_area_permissions` lists
  those roles and what they had.
- System prompts are combined as built-in role → global → model-specific → project → locked rules.
  Chat, Tagging and Judge prompts are managed separately, and the locked rules (answer only from
  sources, treat sources as data, answer in the question's language, cite sources) always come last.
- When no usable source is found, a question that is not written in Chinese, Japanese or Korean gets
  the reply in English.
- Automatic tagging no longer uses the Chat model. Without a project or default Tagging model,
  tagging stops with a clear error instead. Every document is re-tagged once the next time it is
  processed.
- An Embedding model that published documents are still searched with cannot be deactivated or
  deleted.
- The Chat and Embedding model choices only offer compatible pairs on every screen that sets them.
- The Embedding model can no longer be changed in the batch project settings; use the Embedding model
  change page. Only one project's vectors are rebuilt at a time; other Embedding changes wait.
- An Embedding change waits until documents in review are approved, rejected or withdrawn and until
  documents being processed finish.
- A Chat, document recognition, Tagging or Embedding model that a project uses cannot be deactivated;
  the message names the projects. The system default Tagging model cannot be deactivated while
  projects use the system default.

### Fixed

- Testing a Gemini model with a wrong API key now reports an authentication failure instead of a
  connection failure.
- The frontend image installs OpenSSL 3.5.10 (`openssl`, `libssl3`, `libcrypto3` 3.5.10-r0); the previous pinned version is no longer available from Alpine.
- The frontend image installs BusyBox 1.37.0-r32 (`busybox`, `busybox-binsh`, `ssl_client`).
- A Judge model reply wrapped in a Markdown code block is read correctly.
- Switching the interface language no longer adds stray text to an error message that names projects
  or documents.

## [0.5.2] - 2026-11-30

Database migration target: **070** (unchanged). The release date is listed on the GitHub Release.

### Fixed

- Publishing a document reports success once its content can be searched, so questions
  asked right after publishing find the new content. Publishing may take up to about one
  second longer.

## [0.5.1] - 2026-11-30

Database migration target: **070** (unchanged). The release date is listed on the GitHub Release.

### Changed

- Release packages use a new signed format that contains only the files needed to install
  and run NomoSmart. Verify a 0.5.1 package with `--purpose signed-release`; packages up to
  and including 0.5.0 keep using `--purpose local-risk-reviewed-release`.
- The protocol installer accepts `purpose = "signed-release"` in its release settings.
- README and documentation: the 0.5.0 feature list and screenshots, and the package
  verification command for both package formats.

## [0.5.0] - 2026-11-29

Database migration target: **070**.

### Added

- A redesigned interface: light and dark themes, a sidebar with mobile tab navigation,
  bundled fonts and a new logo. Home shows KPIs and a pending list; projects can be
  filtered by status; the approval workbench has tabs, a wide-screen preview and a
  comparison with the previously published version; reports have quick date ranges, an
  overview and approval statistics; the graph shows totals and node-type filters.
- Approval due dates: a pending approval is due 48 hours after it was submitted. The
  approval workbench and home mark items as overdue, due today or due on a date, and the
  workbench can list the earliest due first.
- Last sign-in time in the System Management user list (System Management only).
- Reports show the positive share of end-user feedback on Public API answers (the latest
  feedback per answer, within the report period).
- Same-content check before upload: files whose content already exists in the project are
  skipped by default, with an option to upload them anyway.
- API (additions only): `due_at` and `sort=due` on `GET /api/v1/approvals/pending`;
  `last_login_at` on the System Management user list and user detail;
  `POST /api/v1/projects/{id}/documents/duplicate-check`;
  `GET /api/v1/reports/approval-stats`; `GET /api/v1/approvals/{id}/changes`;
  `GET /api/v1/projects/status-counts`; new report summary cards, project owners and
  counts, graph totals and `department` on `/api/v1/auth/me`. Details are in each
  endpoint's API documentation.

### Changed

- Interface wording follows one copy guide: 簽核 for approvals, 專案負責人 for Project Owner,
  系統管理員 for the system administrator role.
- Home lists a returned submission only until the document is submitted again.
- The approval detail no longer shows a fixed "submission reason"; the product has no
  such field.
- The README no longer changes with each release. Version history moved to this file,
  upgrade steps to [UPGRADING.md](UPGRADING.md), and security reporting to
  [SECURITY.md](SECURITY.md).

### Fixed

- Times in the chat test conversation history follow the interface language instead of the
  browser language.
- Cancelled batch-validation items show "Cancelled" in the chat test instead of an error
  or "Queued".
- After verifying an OIDC candidate with an external sign-in, System settings shows the
  button to apply the verified settings.
- Signing out in one tab shows "Signed out" in the other tabs of the same session instead
  of "Session expired".
- Approval statistics accept dates without a time zone offset (read as UTC).

## [0.4.2] - 2026-11-26

Database migration target: **069**.

### Added

- Retrieval depth and breadth (Top K / Top P) in System settings → Question answering:
  Top K (chunks per question, 1–20, default 5), Top P (share of the reranked score to
  keep, 0.1–1.0, default 1.0) and a minimum score (0–1, default 0). Sub-questions inherit
  K and P. Chat, batch validation and the public API (`nomosmart:top_k`, new
  `nomosmart:top_p`) can set them per question.
- A retrieval trace, with the timing of each stage, on chat records and validation items.
- Optional reranking: register a Reranker model (a service with a `/rerank` endpoint,
  for example TEI with bge-reranker-v2-m3; not part of the installer), enable it in
  System settings and let Project Owners enable it per project. If the reranker fails or
  times out, the answer falls back to the normal ranking.
- Project settings administration: administrators view all projects and set, one by one
  or in batches, the chat, embedding and OCR models, members and roles (including handing
  over the Owner role) and the reranking switch.
- API: `GET/PATCH /api/v1/projects/{id}/retrieval-settings`,
  `GET /api/v1/system/project-settings`, `GET /api/v1/system/project-settings/{id}`,
  `POST /api/v1/system/project-settings/batch`, and `model_type: "Reranker"` on
  `POST /api/v1/models`.

### Changed

- Each sub-question now retrieves K chunks (default 5) instead of 2.
- When `/responses` does not send `nomosmart:top_k`, the system setting
  `retrieval_top_k` (default 5, as before) is used.

### Fixed

- After a single-file upload, the dialog opens the document at the station waiting for
  confirmation instead of staying open.
- The answer judge and citation cards now include each chunk's section heading, so a key
  sentence recognized as a heading no longer makes the judge report missing citations.
- Review-route help text no longer mentions the removed manager delegates.

## [0.4.1] - 2026-11-23

Database migration target: **068**.

### Added

- Before a submission is sent, the reviewer is shown: the submitter's manager, or other
  Project Owners when the optional "send to Project Owner" setting is on. If nobody can
  review, the submission is refused (`409 review_route_unavailable`).
- Approval administration (System management → Approval): authorized administrators
  reassign a manager-stage review, return a submission at any stage and filter
  submissions nobody can handle. It never approves. Permission
  `Approval.ApprovalAdministration` is granted to the built-in `system-admin` role.

### Changed

- A submitter can never approve or return their own submission, even as Project Owner
  (`403 approval_self_review_forbidden`).
- Next.js 16.4.5.

### Removed

- Manager delegates: the user editor no longer sets a delegate, and the user API no
  longer returns `manager_delegate_*` fields and returns `422` when they are sent. The
  database keeps the old columns and data.

### Fixed

- An answer stream the client leaves while it is starting is recorded as cancelled, and
  its `Idempotency-Key` replays the cancellation.
- The soft-deleted residue maintenance tool works on the 0.4.0 schema again and stops
  when the residue still has chunk references.
- Application key rotation also covers follow-up question rewrites and replayed public
  responses.
- `nomosmart-install finalize` only uses running Backend pods during a rolling update and
  retries once on another pod.

## [0.4.0] - 2026-11-21

Database migration target: **067**.

### Added

- Four-station extraction: full text, chunks, tags and references, and embeddings and
  submission. Every station waits for an editor's confirmation, editors can go back to an
  earlier station while unchanged chunks keep their work, and chunks can be added by
  selecting text. Every extraction entry point uses the four stations.
- Document names can be edited and are unique across the site.
- References and supersedes: station 3 finds citations of other documents and
  "this rule replaces X" statements, and editors can correct them. The graph shows
  reference and supersede lines, and a superseded document shows which newer one
  replaces it.
- Question answering routes questions about references through the reference data and
  splits a question that asks several things into sub-questions. Its options moved to
  System settings → Question answering and apply without redeploying.
- Submission evidence shows reference counts, unmapped references and overlapping chunk
  groups.
- The in-product API guide has a quick start and a limits section.
- External question answering can retry with the same `Idempotency-Key` when the failure
  happened before the model was called. All API logs include `error_code`.
- `python -m app.deployment.backfill_relations` adds supersede relations to existing
  documents.

### Changed

- A submission can no longer be cancelled; only the reviewer returns it
  (`POST /api/v1/approval-requests/{id}/cancel` returns `409 approval_cancel_removed`).
  When the reviewer's account is disabled or missing, a Project Owner can return it but
  not approve it.
- A document under review cannot be deleted (`409 document_review_pending`).
- Processing states and setting updaters are shown in words, and dialogs and buttons
  follow one style.

### Fixed

- Deleting a chunk no longer always returns 409; its reference records are deleted with
  it.
- Deleting a document while it is queued for extraction no longer blocks the dispatch
  queue.
- A deleted document no longer leaves a pending review, and an approved version of a
  deleted document can no longer be published.
- Copied extractions no longer stop at station 3.
- The question answering settings page no longer fails.
- Deleting a referenced document returns its references to "unmapped" so they can map
  again.
- Station 4 no longer fails forever when a model returns `-0.0` in a vector.
- Helm values and the Compose environment example default to migration target 067.

## [0.3.0] - 2026-11-16

Database migration target: **063**. This release contains breaking changes to the API,
data services and Helm values.

### Added

- One Open Responses question-answering API for external systems
  (`POST /api/public/v1/responses`, API key) and in-product chat testing
  (`POST /api/v1/responses`, session), with JSON and SSE streaming and `url_citation`
  annotations. `Idempotency-Key` is optional. Feedback goes to
  `POST /api/public/v1/responses/{resp_id}/feedback`.
- Multi-turn conversations through `previous_response_id`, limited to the same API key,
  employee and project; follow-up questions are rewritten before search. Limits:
  `CHAT_HISTORY_MAX_TURNS` (5) and `CHAT_HISTORY_MAX_CHARACTERS` (12000).
- Single- or multi-turn mode for chat testing.
- Multi-turn scenarios in CSV batch validation (`conversation_key` and `turn` columns,
  `VALIDATION_SCENARIO_MAX_TURNS`, default 20) with a scenario pass rate.

### Removed

- FTP, FTPS and SFTP data services. Existing ones stay visible but fail with
  `unsupported_protocol`; creating them returns 422. Helm values `ftpsCa` and
  `sftpKnownHosts` and the related environment variables are removed.
- The old chat endpoints (`/api/public/v1/projects/{id}/chat`, `.../chat/stream`,
  `/api/public/v1/chat/responses/{id}/feedback`, `/api/v1/projects/{id}/chat/query`) now
  return 404.
- Unused code.

## [0.2.5] - 2026-11-15

Database migration target: **061**.

### Added

- `python -m app.deployment.document_execution_recovery preview|commit` recovers one
  stuck document execution after a worker disappeared; both outcomes are audited.
- An unexpected error inside a worker marks the document as failed and retryable instead
  of pausing all document processing.
- `nomosmart-package init` and `./nomosmart up` accept signed v5 packages with a trusted
  release fingerprint and pin the package's image digests.

### Changed

- OpenAI chat and judge models use the Responses API; V061 migrates existing models. The
  connection test sends a minimal real request and reports missing models,
  authentication failures and rejected formats separately. Projects need an OCR model.

### Fixed

- Submitting a document while it is still finalizing returns
  `409 document_processing_finalizing` instead of blocking finalization for every
  document.
- The OCR output limit now uses the smaller of the system setting and the model's
  capability.
- Two documents creating the same new tag at the same time no longer leave one stuck.
- `nomosmart-package init` works with signed v5 packages again.

## [0.2.4] - 2026-11-10

Database migration target: **057**.

### Added

- System settings in seven categories (people and permissions, identity and directory,
  AI models, documents and knowledge, API keys, general, system status) with search,
  draft protection and re-authentication where needed.
- Separate API key management.
- Per-section version conditions so administrators do not overwrite each other.
- Retention of returned documents follows the setting at the time and is cleaned up by
  the normal background flow.

### Changed

- Administration API clients without a settings version condition receive `428`.

### Fixed

- A wrong password during sign-in or re-authentication no longer shows as 502.
- HTTP remote files are checked against the size limit before or while downloading.
- Archiving an unfinished document version no longer fails on a foreign key.

## [0.2.3] - 2026-11-07

Database migration target: **056**. New databases start from the B054 baseline.

### Added

- Original PDFs are sent directly to a configured LLM document model that returns
  Markdown; TXT and Markdown are read directly. PDF capability settings, input counting,
  document budgets and recognition receipts.
- Sign-in through any OIDC provider or directly through LDAP / Windows AD, with direct
  user and group synchronization, a daily sync time and time zone, and connection
  settings managed in the web interface.
- Server sessions that sign out after 30 minutes of inactivity.
- A refreshed sign-in page, language menu, responsive header and drop-down menus.

### Changed

- Authentication contract 2: choose external OIDC or LDAP/AD. Keycloak Admin API is no
  longer needed; existing browser sessions must sign in again.

### Removed

- Local OCR, text extraction, page rendering, page splitting and automatic fallbacks.
  Every new PDF needs a compatible native document model.
- Built-in Keycloak service dependencies in Compose and Helm, and remaining Keycloak
  wording.

### Fixed

- Copying an extraction with the old and new tokenization formats.
- A cancelled submission no longer stays pending.
- Judge usage keeps the real document version, and deletion decisions keep usage,
  billing and audit records.
- The maintenance cleanup tool accepts the shared LDAP session.
- The title, page title and PDF state labels follow the selected language.

### Dependencies

- Updated application image dependencies.

## [0.2.2] - 2026-10-25

Database migration target: **053**.

### Added

- Filters on the approval list (project, document, submitter, stage, result, date).
- A Traditional Chinese / English switch on the sign-in page.
- Readable browser tab titles, an error recovery screen, and copy buttons in API
  examples.
- Installation packages with an OpenPGP signature, SHA256 checksums and an SBOM.

### Changed

- The approval API prefers `submitter_id`; `editor_id` remains an alias.

### Removed

- The site-wide search entry in the header; each module keeps its own search.

### Fixed

- Approval and publish lists beyond 100 items, total counts and paging.
- Load failures shown as empty data, and stale report requests overwriting current
  results.
- Interrupted CSV exports reported as successful downloads.
- Model validation stuck in the queue after a failed pre-check.
- OIDC re-authentication now uses the configured internal token and JWKS endpoints.
- Dialog focus, keyboard use, graph zoom and drag limits, narrow layouts, form errors,
  notification language, button contrast and touch sizes.

### Dependencies

- Updated Next.js, certifi and development tooling dependencies.

## [0.2.1] - 2026-10-17

Database migration target: **053**.

### Added

- Unified notifications and dialog prompts, and a compact icon toolbar for extraction.
- Background layout, cached initial positions and less recalculation in the knowledge
  graph.
- Enterprise CA support for FTPS, and a separate maintenance command that cleans up
  expired derived data of soft-deleted documents.

### Changed

- Knowledge document uploads accept only PDF, UTF-8 TXT and Markdown.

### Fixed

- Duplicate submissions, query failures shown as empty data and wrong update prompts.
- Model checks, API key expiry, list and search completeness, role updates and data
  source credential references.
- Sign-in stuck in development mode, incomplete Docker build exclusions and stale local
  build caches.
- FTPS certificate and host name validation, and FTP/FTPS access errors reported as
  missing files.
- Replacement of chunks, vectors, tags, indexes and graph data after OCR content edits.

## [0.2.0] - 2026-10-11

Database migration target: **053**.

### Added

- Editing the whole document after OCR, which updates chunks, tags, vectors, indexes and
  the graph.
- PDF pages are rendered to images for OCR, with output budgets configured in the
  database (default 10,000 tokens per page and 1,000,000 per document).

### Changed

- Better retry actions, progress details, number formatting, continuous reading and
  source highlights. Chunking keeps paragraphs, sentences and tables intact where
  possible.

### Fixed

- Replaced derived data is removed, and query model usage is kept when later retrieval
  fails.

## [0.1.2] - 2026-10-03

Database migration target: **051**.

### Added

- `./nomosmart up`, `status`, `logs` and `down`: one command prepares random passwords,
  TLS, configuration, all services, migration and bootstrap and waits for HTTPS
  readiness. Supports localhost, custom ports and `./nomosmart up --build`.

### Removed

- Unused code and dependencies.

### Fixed

- Access scope of the approval and citation APIs, and error display when approvals fail
  to load.
- OIDC callbacks exchanged twice or arriving late; temporary cookies are isolated per
  sign-in flow, and the sign-in pages are consistent in both languages.

## [0.1.1] - 2026-10-01

Database migration target: **051**.

### Added

- A generic static PV and external services configuration contract, and a Docker Desktop
  guide with a dedicated Ingress, capacity checks and cleanup.

### Fixed

- Compose PostgreSQL secret file permissions and initialization, with separate
  administration, migration, application and Keycloak database identities.
- Redis / Sentinel authentication, internal TLS host names, per-file read-only CA mounts,
  and trust and discovery for a private HTTPS Keycloak.
- Example names and internal addresses removed; installation passwords are generated and
  stored in protected files.

### Dependencies

- Next.js 16.3.8 and PyJWT 2.15.0.

## [0.1.0] - 2026-09-30

Database migration target: **051**. First release.

### Added

- Import documents and connected sources; parsing, OCR, Markdown conversion and
  embeddings.
- Document versions, review and publishing, search, graph relationships and answers with
  source citations.
- Keycloak OIDC, LDAP and Windows AD with project permissions and local roles.
- Installation with Docker Compose or Kubernetes, using bundled or existing external
  services.
- A B051 baseline for new databases; existing databases keep the V001–V051 history.

[Unreleased]: https://github.com/crispkid/Nomosmart/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.5.0
[0.4.2]: https://github.com/crispkid/Nomosmart/releases/tag/v0.4.2
[0.4.1]: https://github.com/crispkid/Nomosmart/releases/tag/v0.4.1
[0.4.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.4.0
[0.3.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.3.0
[0.2.5]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.5
[0.2.4]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.4
[0.2.3]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.3
[0.2.2]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.2
[0.2.1]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.1
[0.2.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.2.0
[0.1.2]: https://github.com/crispkid/Nomosmart/releases/tag/v0.1.2
[0.1.1]: https://github.com/crispkid/Nomosmart/releases/tag/v0.1.1
[0.1.0]: https://github.com/crispkid/Nomosmart/releases/tag/v0.1.0
