"""Durable content-index ownership and complete external residue discovery.

CHG-604: in the scale layout a version's staging content is a target inside a shared staging index (reference
`<index>#<target>`, see index_layout); discovery, ownership and deletion handle both forms.

Content edits write to their own OpenSearch staging index (`<staging base>-edit-<update id hex>`). Before the first
external write, document_content_updates calls `persist_index_intent` to commit an ownership intent to the update's
checkpoint; extraction_pipeline writes the same intent into the index mapping `_meta`. Cleanup
(content_update_cleanup, soft_deleted_residue_cleanup, staging_retention) uses these helpers to find every index
of a version and to prove an index is ours before deleting it. Any doubt raises `content_cleanup_protected` (409),
so data is kept rather than deleted.
"""
from __future__ import annotations

import json
import re
from uuid import UUID

from sqlalchemy import or_, select

from app.core.errors import AppError
from app.db.models import ActiveVersionManifest, DocumentContentUpdate, DocumentVersion, EmbeddingBuild, PipelineRunStep
from app.domain import evidence_mentions

OWNER_FORMAT = "content-index-owner-v1"
OWNER_META = "nomosmart_content_owner"
BATCH_SIZE = 200


def protected():
    return AppError("content_cleanup_protected", "Index ownership or references cannot be verified", status_code=409)


def index_intent(job, project, version, index_name: str) -> dict:
    """Ownership record for an edit's staging index; refused unless the job matches this project version."""
    if (job.project_id != project.id or job.document_id != version.document_id
        or job.document_version_id != version.id or job.project_generation != project.work_generation
        or not re.fullmatch(r"[0-9a-f]{64}", job.target_sha256) or job.target_revision < 1):
        raise protected()
    return {"format": OWNER_FORMAT, "index_name": index_name, "project_id": str(project.id),
            "document_id": str(version.document_id), "document_version_id": str(version.id),
            "update_id": str(job.id), "project_generation": job.project_generation,
            "expected_lock": job.expected_lock, "target_revision": job.target_revision,
            "target_sha256": job.target_sha256}


def persist_index_intent(session, job, project, version, index_name: str) -> dict:
    from app.domain.extraction_pipeline import staging_index_name
    from app.core.config import get_settings
    from app.domain import index_layout
    base = staging_index_name(get_settings().opensearch_index_prefix, project.id, version.id)
    # CHG-604: the name may be a shared staging reference; its target is the edit name.
    if index_layout.ref_target(index_name) != base+"-edit-"+job.id.hex or not index_layout.ref_belongs_to(index_name, base):
        raise protected()
    intent = index_intent(job, project, version, index_name)
    existing = (job.checkpoint or {}).get("staging_index_intent")
    # A retry must reproduce the recorded intent exactly; a different one means the job or project state changed.
    if existing is not None and existing != intent:
        raise protected()
    job.checkpoint = {**(job.checkpoint or {}), "staging_index_intent": intent}
    # Committed first so a crash after the write still leaves a durable record that lets cleanup find the index
    # (known_index_names) and verify it.
    session.commit()  # Before the first external create/delete/bulk operation.
    return intent


def _scope(intent, project_id, document_id, version_id, index_name):
    return (isinstance(intent, dict) and intent.get("format") == OWNER_FORMAT
            and intent.get("index_name") == index_name
            and intent.get("project_id") == str(project_id)
            and intent.get("document_id") == str(document_id)
            and intent.get("document_version_id") == str(version_id))


def verify_external_owner(adapter, index_name, project_id, document_id, version_id, *, known=False, intent=None):
    """Name prefix alone is never proof; unknown empty indices cannot be adopted.

    Returns False when the index does not exist, True when it is provably owned by this version: a single concrete
    index (not an alias), its `_meta` owner record, when present, matching the scope (and `intent`, when given; an
    index without the record skips this comparison: edit indices created before the record existed have none;
    the name, scope and foreign-document checks still apply, CHG-562 D562-01), and no documents from another project/document/version. `known` means the name is recorded in PostgreSQL (known_index_names);
    only then may an empty index without documents to prove scope be accepted. Raises protected() otherwise.
    """
    from app.domain import index_layout
    if index_layout.is_shared(index_name):
        return _verify_shared_owner(adapter, index_name, project_id, document_id, version_id)
    base = adapter.settings.opensearch_url.rstrip("/") + "/" + index_name
    options = {"allow_missing": True, "read_json": True}
    mapping = adapter.request("GET", base+"/_mapping", **options)
    if mapping is None:
        return False
    if not isinstance(mapping, dict) or set(mapping) != {index_name}:
        raise protected()
    owner = mapping[index_name].get("mappings", {}).get("_meta", {}).get(OWNER_META)
    if owner is not None:
        if not _scope(owner, project_id, document_id, version_id, index_name):
            raise protected()
        try:
            update = str(UUID(owner["update_id"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise protected() from exc
        if (not index_name.endswith("-edit-"+UUID(update).hex)
            or not re.fullmatch(r"[0-9a-f]{64}", str(owner.get("target_sha256", "")))
            or any(type(owner.get(key)) is not int or owner[key] < 1
                   for key in ("target_revision", "project_generation", "expected_lock"))
            or (intent is not None and owner != intent)):
            raise protected()
    count = adapter.request("POST", base+"/_count", b'{"query":{"match_all":{}}}', **options)
    foreign = adapter.request("POST", base+"/_count", json.dumps({"query":{"bool":{"must_not":[
        {"bool":{"filter":[{"term":{"project_id":str(project_id)}},
                             {"term":{"document_id":str(document_id)}},
                             {"term":{"document_version_id":str(version_id)}}]}}
    ]}}}).encode(), **options)
    if (not isinstance(count, dict) or not isinstance(foreign, dict) or foreign.get("count") != 0
        or not isinstance(count.get("count"), int) or count["count"] < 0
        or count.get("_shards", {}).get("failed") != 0 or foreign.get("_shards", {}).get("failed") != 0):
        raise protected()
    if count["count"] == 0 and not known:
        raise protected()
    return True


def _verify_shared_owner(adapter, ref, project_id, document_id, version_id):
    """CHG-604 STAGE604-001: a target inside a shared staging index belongs to the version when every document of the
    target carries the version's full scope. The index itself is shared, so it has no per-version `_meta` record and
    is never deleted; only the target's documents are. An empty target does not exist (False)."""
    from app.domain import index_layout
    index = index_layout.split_ref(ref)[0]
    mapping = adapter.request("GET", adapter.settings.opensearch_url.rstrip("/")+"/"+index+"/_mapping",
                              allow_missing=True, read_json=True)
    if mapping is None:
        return False
    if not isinstance(mapping, dict) or set(mapping) != {index}:
        raise protected()  # An alias or a pattern would make the reference ambiguous.
    count = index_layout.ref_count(adapter, ref)
    foreign = index_layout.ref_count(adapter, ref, must_not=[{"bool": {"filter": [
        {"term": {"project_id": str(project_id)}}, {"term": {"document_id": str(document_id)}},
        {"term": {"document_version_id": str(version_id)}}]}}])
    if (not isinstance(count, dict) or not isinstance(foreign, dict) or foreign.get("count") != 0
        or not isinstance(count.get("count"), int) or count["count"] < 0
        or count.get("_shards", {}).get("failed") != 0 or foreign.get("_shards", {}).get("failed") != 0):
        raise protected()
    return count["count"] > 0


def check_index_references(session, version, index_name):
    """Refuse deletion while anything else still points at the index: a version's extraction artifact, another
    version's embedding build, an active manifest, approval evidence, or another version's content update."""
    if (session.scalar(select(DocumentVersion.id).where(
            DocumentVersion.extraction_artifact_uri == "opensearch://"+index_name).limit(1))
        or session.scalar(select(EmbeddingBuild.id).where(EmbeddingBuild.index_name == index_name,
            or_(EmbeddingBuild.project_id != version.project_id, EmbeddingBuild.document_id != version.document_id,
                EmbeddingBuild.document_version_id != version.id)).limit(1))
        or session.scalar(select(ActiveVersionManifest.id).join(EmbeddingBuild,
            EmbeddingBuild.id == ActiveVersionManifest.embedding_build_id).where(EmbeddingBuild.index_name == index_name).limit(1))
        # CHG-611 MENTGRAPH611-001: approval evidence naming the index, from the trigger-kept evidence_mentions table.
        or evidence_mentions.mentioned(session, [index_name], (evidence_mentions.APPROVAL_EVIDENCE,))
        or session.scalar(select(DocumentContentUpdate.id).where(
            DocumentContentUpdate.document_version_id != version.id,
            or_(DocumentContentUpdate.checkpoint["staging_index"].astext == index_name,
                DocumentContentUpdate.checkpoint["staging_index_intent"]["index_name"].astext == index_name)).limit(1))):
        raise protected()


def known_index_names(session, version_id) -> set[str]:
    """Every index name PostgreSQL has recorded for the version: embedding builds, staging_index pipeline steps,
    and content-update checkpoints (including intents whose external write may never have been confirmed)."""
    names = set(session.scalars(select(EmbeddingBuild.index_name).where(
        EmbeddingBuild.document_version_id == version_id).execution_options(yield_per=BATCH_SIZE)))
    pipelines = select(DocumentContentUpdate.pipeline_run_id).where(DocumentContentUpdate.document_version_id == version_id)
    names.update(session.scalars(select(PipelineRunStep.artifact_payload["index_name"].astext).where(
        PipelineRunStep.run_id.in_(pipelines), PipelineRunStep.step_name == "staging_index").execution_options(yield_per=BATCH_SIZE)))
    for checkpoint in session.scalars(select(DocumentContentUpdate.checkpoint).where(
            DocumentContentUpdate.document_version_id == version_id).execution_options(yield_per=BATCH_SIZE)):
        names.add((checkpoint or {}).get("staging_index"))
        intent = (checkpoint or {}).get("staging_index_intent")
        if isinstance(intent, dict):
            names.add(intent.get("index_name"))
    return names - {None, ""}


def discover_indices(adapter, base_name):
    """List live indices for a staging base name (hidden and closed included, via expand_wildcards=all).

    Only the base itself or `<base>-edit-<32 hex>` is expected; any other name sharing the prefix cannot be
    attributed to this version, so the whole discovery is refused rather than filtered.
    """
    payload = adapter.request("GET", adapter.settings.opensearch_url.rstrip("/")+
        "/_cat/indices/"+base_name+"*?format=json&h=index&expand_wildcards=all", read_json=True)
    if not isinstance(payload, list) or any(not isinstance(row, dict) or not isinstance(row.get("index"), str) for row in payload):
        raise protected()
    names = {row["index"] for row in payload}
    if any(not re.fullmatch(re.escape(base_name)+r"(?:-edit-[0-9a-f]{32})?", name) for name in names):
        raise protected()
    # CHG-604: the version's targets inside shared staging indexes, under the same naming rule.
    from app.domain import index_layout
    shared = index_layout.discover_shared_refs(adapter, base_name)
    if any(not index_layout.ref_belongs_to(ref, base_name) for ref in shared):
        raise protected()
    return names | shared
