"""Upgrade existing search indices in place to the CHG-578 text layout (REINDEX578-001, D578-02).

Chunks written before CHG-578 carry four text copies that nothing reads. New writes already use the new layout
(no copies, `search_text_revision`). This job brings the older chunks of every v2 index under the configured prefix
to the same layout:

1. add the `search_text_revision` field to the index mapping;
2. start one `_update_by_query` over the chunks without the current revision, which removes the copies and sets the
   revision, re-indexing each chunk from its own stored source. The stored vector and every identity field stay as
   they are; no model is called. A later layout change (for example a new sub-field) raises the revision and reuses
   this job.

The job runs from Beat. It does nothing for an index whose chunks are all current or that already has an
update-by-query running, so it can run often and resume after any interruption. Retrieval keeps working throughout:
searches read `retrieval_text` and the identity fields, which every chunk keeps.
"""
from __future__ import annotations

import json
import logging

from app.core.config import Settings, get_settings
from app.domain.extraction_pipeline import SEARCH_TEXT_REVISION, UNREAD_TEXT_COPIES
from app.domain.index_layout import excludes_vector
from app.integrations import opensearch_client

logger = logging.getLogger("nomosmart.search_upgrade")

# v2 chunks not yet at the current revision (v1 indices search the copies and are left alone, D578-04).
PENDING_QUERY = {
    "bool": {
        "filter": [{"range": {"mapping_version": {"gte": 2}}}],
        "must_not": [{"term": {"search_text_revision": SEARCH_TEXT_REVISION}}],
    }
}
UPGRADE_SCRIPT = (
    "for (String field : params.fields) { ctx._source.remove(field); } "
    "ctx._source.search_text_revision = params.revision;"
)


def _request(settings: Settings, method: str, path: str, payload: dict | None = None, *, allow_missing: bool = False) -> dict:
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    result = opensearch_client.request(settings, method, f"{settings.opensearch_url.rstrip('/')}{path}", body,
                                       errors=opensearch_client.STAGING_ERRORS, allow_missing=allow_missing, read_json=True,
                                       timeout=30)
    return result if isinstance(result, dict) else {}


def _running_indices(settings: Settings) -> set[str]:
    tasks = _request(settings, "GET", "/_tasks?actions=*byquery&detailed=true")
    running: set[str] = set()
    for node in (tasks.get("nodes") or {}).values():
        for task in (node.get("tasks") or {}).values():
            description = str(task.get("description") or "")
            running.update(part.split("]", 1)[0] for part in description.split("[")[1:])
    return running


def upgrade_search_text_indices(settings: Settings | None = None, *, pattern: str | None = None) -> dict[str, list[str]]:
    """Start the in-place upgrade for every index that still has older chunks; returns index names by outcome.

    `pattern` narrows the indices (it must start with the configured prefix); Beat uses every prefixed index."""
    settings = settings or get_settings()
    pattern = pattern or f"{settings.opensearch_index_prefix}*"
    if not pattern.startswith(settings.opensearch_index_prefix):
        raise ValueError("pattern must start with the configured index prefix")
    mappings = _request(settings, "GET", f"/{pattern}/_mapping", allow_missing=True)
    outcome: dict[str, list[str]] = {"started": [], "running": [], "current": []}
    running: set[str] | None = None
    for index, body in sorted(mappings.items()):
        properties = ((body or {}).get("mappings") or {}).get("properties") or {}
        if "embedding_vector" not in properties or "retrieval_text" not in properties:
            continue  # not a chunk index
        if excludes_vector(body or {}):
            # CHG-604 SOURCE604-001: `_source` has no vector, so an update-by-query would drop it. Layout-3 indexes
            # are written in the current text layout; later layout changes rewrite them from PostgreSQL.
            outcome["current"].append(index)
            continue
        pending = _request(settings, "POST", f"/{index}/_count", {"query": PENDING_QUERY}).get("count")
        if not pending:
            outcome["current"].append(index)
            continue
        if running is None:
            running = _running_indices(settings)
        if index in running:
            outcome["running"].append(index)
            continue
        _request(settings, "PUT", f"/{index}/_mapping", {"properties": {"search_text_revision": {"type": "integer"}}})
        _request(settings, "POST", f"/{index}/_update_by_query?conflicts=proceed&refresh=true&wait_for_completion=false", {
            "query": PENDING_QUERY,
            "script": {"lang": "painless", "source": UPGRADE_SCRIPT,
                       "params": {"fields": list(UNREAD_TEXT_COPIES), "revision": SEARCH_TEXT_REVISION}},
        })
        outcome["started"].append(index)
    if outcome["started"] or outcome["running"]:
        logger.info("search_text_upgrade", extra={key: len(value) for key, value in outcome.items()})
    return outcome
