"""Search index layouts per Embedding Profile (CHG-604).

Layout 1 is the original layout: lucene HNSW with float32 vectors, the vector kept in `_source`, one published index
per profile and one staging index per document version. Layout 3 is the scale layout:

- QUANT604-001: faiss HNSW with `compression_level: 2x` (fp16 scalar quantization), cosine similarity, in memory;
- SHARD604-001: `OPENSEARCH_INDEX_SHARDS` primary shards for every new index;
- SOURCE604-001: `_source` leaves the vector out; each document carries `vector_checksum` (the CHG-602 SHA256 of the
  float32 bytes) instead, and write verification compares that checksum. A layout-3 index can therefore never be
  rewritten from its own `_source` (no `_update_by_query`, `_reindex` or partial update): layout changes rewrite
  documents from the vectors PostgreSQL keeps;
- STAGE604-001: one shared staging index per profile. A document version's staging content is a *staging target*
  inside it (the former per-version index name, `<base>` or `<base>-edit-<32 hex>`). The reference PostgreSQL keeps
  for such content (`extraction_artifact_uri`, `EmbeddingBuild.index_name`, content-update checkpoints) is
  `<shared index>#<target>`; a legacy reference is the plain per-version index name.

Every name, mapping and per-reference operation comes from this module, so callers handle both layouts the same way.
Profiles switch from layout 1 to 3 through `index_layout_upgrade` (LAYOUT604-001).
"""
from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID

from app.core.errors import AppError

LEGACY_LAYOUT = 1
CURRENT_LAYOUT = 3
LAYOUT_SUFFIX = "-l3"
REF_SEPARATOR = "#"
# Faiss fp16 (D604-01): `2x` resolves to `encoder: sq, type: fp16` on OpenSearch 2.19.
COMPRESSION_LEVEL = "2x"
VECTOR_MODE = "in_memory"


def layout_of(profile: Any) -> int:
    return int(getattr(profile, "index_layout", None) or LEGACY_LAYOUT)


def is_current(profile: Any) -> bool:
    return layout_of(profile) >= CURRENT_LAYOUT


def published_index(prefix: str, profile_id: UUID, layout: int) -> str:
    name = f"{prefix}-published-profile-{str(profile_id)[:8]}"
    return (name + (LAYOUT_SUFFIX if layout >= CURRENT_LAYOUT else "")).lower()


def published_index_for(session, prefix: str, profile_id: UUID) -> str:
    from app.db.models import EmbeddingProfile

    return published_index(prefix, profile_id, layout_of(session.get(EmbeddingProfile, profile_id)))


def shared_staging_index(prefix: str, profile_id: UUID) -> str:
    return f"{prefix}-staging-profile-{str(profile_id)[:8]}{LAYOUT_SUFFIX}".lower()


def shared_staging_pattern(prefix: str) -> str:
    return f"{prefix}-staging-profile-*{LAYOUT_SUFFIX}".lower()


def staging_ref(prefix: str, profile: Any, target: str) -> str:
    """The reference for a staging target written with `profile`'s layout."""
    if not is_current(profile):
        return target
    return f"{shared_staging_index(prefix, profile.id)}{REF_SEPARATOR}{target}"


def split_ref(ref: str) -> tuple[str, str | None]:
    """(physical index, staging target or None for a legacy per-version index)."""
    index, separator, target = ref.partition(REF_SEPARATOR)
    return (index, target) if separator else (ref, None)


def ref_target(ref: str) -> str:
    """The logical staging name: the target of a shared reference, the index itself for a legacy one."""
    index, target = split_ref(ref)
    return target if target is not None else index


def is_shared(ref: str) -> bool:
    return split_ref(ref)[1] is not None


def ref_belongs_to(ref: str, base: str) -> bool:
    """True when the reference is this version's staging name (`base` or `base-edit-<32 hex>`).

    A shared reference must also point at a shared staging index of the same prefix."""
    index, target = split_ref(ref)
    name_ok = lambda name: re.fullmatch(re.escape(base) + r"(?:-edit-[0-9a-f]{32})?", name) is not None  # noqa: E731
    if target is None:
        return name_ok(index)
    prefix = base.rsplit("-staging-", 1)[0]
    return name_ok(target) and re.fullmatch(re.escape(prefix) + r"-staging-profile-[0-9a-f]{8}" + re.escape(LAYOUT_SUFFIX),
                                            index) is not None


def document_id(ref: str, version_id: UUID, chunk_id: UUID) -> str:
    target = split_ref(ref)[1]
    return f"{target}:{chunk_id}" if target is not None else f"{version_id}:{chunk_id}"


def target_filters(ref: str) -> list[dict]:
    target = split_ref(ref)[1]
    return [] if target is None else [{"term": {"staging_target": target}}]


def apply_layout(mapping: dict, profile: Any) -> dict:
    """Turn a layout-1 index mapping into the profile's layout (no change for layout 1)."""
    if not is_current(profile):
        return mapping
    properties = mapping["mappings"]["properties"]
    properties["embedding_vector"] = {
        "type": "knn_vector",
        "dimension": profile.vector_dimension,
        "mode": VECTOR_MODE,
        "compression_level": COMPRESSION_LEVEL,
        "method": {"name": "hnsw", "space_type": "cosinesimil", "engine": "faiss"},
    }
    properties["vector_checksum"] = {"type": "keyword"}
    properties["staging_target"] = {"type": "keyword"}
    properties["index_layout"] = {"type": "integer"}
    mapping["mappings"]["_source"] = {"excludes": ["embedding_vector"]}
    return mapping


def apply_index_settings(mapping: dict, profile: Any, settings) -> dict:
    """Replica count (CHG-579) for every index; primary shards (SHARD604-001) for a new layout-3 index."""
    from app.domain.index_replicas import index_replica_count

    mapping["settings"]["index"]["number_of_replicas"] = index_replica_count(settings)
    if is_current(profile):
        mapping["settings"]["index"]["number_of_shards"] = int(settings.opensearch_index_shards)
    return mapping


def layout_fields(profile: Any, vector: list[float], ref: str | None = None) -> dict:
    """Extra document fields for a layout-3 index; empty for layout 1."""
    if not is_current(profile):
        return {}
    from app.domain.vector_checksum import vector_checksum

    fields: dict[str, Any] = {"vector_checksum": vector_checksum(vector), "index_layout": CURRENT_LAYOUT}
    target = split_ref(ref)[1] if ref else None
    if target is not None:
        fields["staging_target"] = target
    return fields


def mapping_matches_layout(vector_field: dict, source: dict | None, profile: Any) -> bool:
    """The live vector mapping has the profile's dimension and, for layout 3, the scale settings."""
    if not isinstance(vector_field, dict) or vector_field.get("dimension") != profile.vector_dimension:
        return False
    if not is_current(profile):
        return True
    method = vector_field.get("method") or {}
    excludes = (source or {}).get("excludes") or []
    return (vector_field.get("compression_level") == COMPRESSION_LEVEL and method.get("engine") == "faiss"
            and method.get("space_type") == "cosinesimil" and "embedding_vector" in excludes)


def excludes_vector(index_mapping: dict) -> bool:
    """True for an index whose `_source` leaves the vector out (never rewrite it from `_source`)."""
    source = (index_mapping.get("mappings") or {}).get("_source") or {}
    return "embedding_vector" in (source.get("excludes") or [])


# Per-reference operations. `adapter` is any object with `settings` and `request(method, url, body, **options)`
# (the staging and published OpenSearch adapters).

def _url(adapter, index: str) -> str:
    return adapter.settings.opensearch_url.rstrip("/") + "/" + index


def ref_count(adapter, ref: str, filters: list[dict] | None = None, must_not: list[dict] | None = None) -> dict | None:
    """`_count` of the reference's documents (optionally narrowed); None when the physical index does not exist."""
    index, _ = split_ref(ref)
    query = {"bool": {"filter": target_filters(ref) + list(filters or [])}}
    if must_not:
        query["bool"]["must_not"] = must_not
    result = adapter.request("POST", _url(adapter, index) + "/_count", json.dumps({"query": query}).encode(),
                             allow_missing=True, read_json=True)
    if result is not None and not isinstance(result, dict):
        raise AppError("content_cleanup_protected", "Index ownership or references cannot be verified", status_code=409)
    return result


def ref_exists(adapter, ref: str) -> bool:
    """A legacy index exists while OpenSearch has it; a shared target exists while it holds documents."""
    index, target = split_ref(ref)
    if target is None:
        return adapter.request("GET", _url(adapter, index), allow_missing=True, read_json=True) is not None
    result = ref_count(adapter, ref)
    if result is None:
        return False
    if type(result.get("count")) is not int or result.get("_shards", {}).get("failed") != 0:
        raise AppError("staging_retention_unconfirmed", "Staging cleanup is unconfirmed", status_code=503)
    return result["count"] > 0


def ref_delete(adapter, ref: str, *, project_id: UUID, version_id: UUID) -> None:
    """Delete a legacy index, or a shared target's documents of this project version (never another target's)."""
    index, target = split_ref(ref)
    if target is None:
        adapter.request("DELETE", _url(adapter, index), allow_missing=True)
        return
    query = {"bool": {"filter": target_filters(ref) + [{"term": {"project_id": str(project_id)}},
                                                       {"term": {"document_version_id": str(version_id)}}]}}
    result = adapter.request("POST", _url(adapter, index) + "/_delete_by_query?conflicts=proceed&refresh=true",
                             json.dumps({"query": query}).encode(), allow_missing=True, read_json=True, timeout=60)
    if result is not None and (not isinstance(result, dict) or result.get("timed_out") is not False or result.get("failures")):
        raise AppError("staging_retention_unconfirmed", "Staging cleanup is unconfirmed", status_code=503)


def discover_shared_refs(adapter, base: str) -> set[str]:
    """Shared-index references whose target starts with this version's staging base."""
    prefix = base.rsplit("-staging-", 1)[0]
    pattern = shared_staging_pattern(prefix)
    body = {"size": 0, "query": {"prefix": {"staging_target": base}},
            "aggs": {"refs": {"terms": {"field": "_index", "size": 1000},
                              "aggs": {"targets": {"terms": {"field": "staging_target", "size": 1000}}}}}}
    result = adapter.request("POST", adapter.settings.opensearch_url.rstrip("/") + "/" + pattern
                             + "/_search?allow_no_indices=true&expand_wildcards=all", json.dumps(body).encode(),
                             allow_missing=True, read_json=True)
    if result is None:
        return set()
    if not isinstance(result, dict) or (result.get("_shards") or {}).get("failed"):
        raise AppError("content_cleanup_protected", "Index ownership or references cannot be verified", status_code=409)
    refs = set()
    for bucket in ((result.get("aggregations") or {}).get("refs") or {}).get("buckets") or []:
        for target in ((bucket.get("targets") or {}).get("buckets")) or []:
            refs.add(f"{bucket['key']}{REF_SEPARATOR}{target['key']}")
    return refs
