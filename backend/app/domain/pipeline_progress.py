"""The records behind the pipeline details, read for all requested runs at once (CHG-635 PIPEBATCH635-001).

One run and many runs use the same code, so the number of queries does not grow with the number of runs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from app.db.models import AIModelUsageEvent, Document, DocumentVersion, OCRDocumentReceipt, PipelineRun, PipelineRunStep
from app.domain.ocr_image_receipts import KEY


def project_pipeline_runs(session: Session, project_id: UUID, pipeline_ids: Sequence[UUID]) -> list[PipelineRun]:
    """The named runs of live documents in this project, in the order asked for; other IDs are left out."""
    rows = session.scalars(
        select(PipelineRun)
        .join(DocumentVersion, DocumentVersion.id == PipelineRun.document_version_id)
        .join(Document, Document.id == PipelineRun.document_id)
        .where(PipelineRun.id.in_(pipeline_ids), PipelineRun.project_id == project_id, DocumentVersion.project_id == project_id,
               DocumentVersion.document_id == Document.id, Document.project_id == project_id, Document.is_deleted.is_(False)))
    found = {run.id: run for run in rows}
    return [found[pipeline_id] for pipeline_id in dict.fromkeys(pipeline_ids) if pipeline_id in found]


def steps_with_summary_payloads(session: Session, run_ids: Sequence[UUID]) -> tuple[list[PipelineRunStep], dict[UUID, dict]]:
    """CHG-575 PERF575-002: progress polling reads only the payload keys the step summary uses.

    A step's artifact payload can hold whole document texts; the summary needs the OCR image
    checkpoint, the error code and the chunking issue. Steps already loaded in the session keep
    their full payload; the summary reads the same keys either way.
    """
    payload = PipelineRunStep.artifact_payload
    rows = session.execute(
        select(PipelineRunStep, payload[KEY], payload["execution_snapshot"][KEY], payload["error_code"], payload["chunking_issue"])
        .options(defer(PipelineRunStep.artifact_payload))
        .where(PipelineRunStep.run_id.in_(run_ids)))
    steps, payloads = [], {}
    for step, checkpoint_value, snapshot_checkpoint, error_code, chunking_issue in rows:
        small = {key: value for key, value in ((KEY, checkpoint_value), ("error_code", error_code),
                                               ("chunking_issue", chunking_issue)) if value is not None}
        if snapshot_checkpoint is not None:
            small["execution_snapshot"] = {KEY: snapshot_checkpoint}
        steps.append(step)
        payloads[step.id] = small
    return steps, payloads


@dataclass(frozen=True)
class StepFacts:
    """What the step summaries read besides the steps themselves; empty for steps outside a session."""

    runs: dict[UUID, PipelineRun] = field(default_factory=dict)
    ocr_snapshots: dict[UUID, dict] = field(default_factory=dict)  # by document version
    paid: frozenset[UUID] = frozenset()
    paid_pages: frozenset[UUID] = frozenset()
    failure_codes: dict[UUID, str | None] = field(default_factory=dict)
    receipts: dict[UUID, Any] = field(default_factory=dict)  # the newest native OCR receipt of a step


def read_step_facts(session: Session, runs: Iterable[PipelineRun], steps: Sequence[PipelineRunStep]) -> StepFacts:
    by_id = {run.id: run for run in runs}
    ocr = [step.id for step in steps if step.step_name == "ocr_extract"]
    failed = [step.id for step in steps if step.status == "failed"]
    snapshots: dict[UUID, dict] = {}
    usage: dict[UUID, bool] = {}
    receipts: dict[UUID, Any] = {}
    if ocr:
        # PERF575-002: only the OCR snapshot, not the whole layout and text in chunk_strategy.
        versions = {by_id[step.run_id].document_version_id for step in steps if step.id in set(ocr) and step.run_id in by_id}
        snapshots = {version_id: snapshot or {} for version_id, snapshot in session.execute(
            select(DocumentVersion.id, DocumentVersion.chunk_strategy["ocr_snapshot"]).where(DocumentVersion.id.in_(versions)))}
        usage = {step_id: paged for step_id, paged in session.execute(
            select(AIModelUsageEvent.pipeline_step_id, func.bool_or(AIModelUsageEvent.metadata_["physical_page"].astext.is_not(None)))
            .where(AIModelUsageEvent.pipeline_step_id.in_(ocr), AIModelUsageEvent.attempted.is_(True))
            .group_by(AIModelUsageEvent.pipeline_step_id))}
        receipts = {row.step_id: row for row in session.execute(
            select(OCRDocumentReceipt.step_id, OCRDocumentReceipt.run_id, OCRDocumentReceipt.document_version_id,
                   OCRDocumentReceipt.status, OCRDocumentReceipt.error_code, OCRDocumentReceipt.usage,
                   OCRDocumentReceipt.usage_event_id, OCRDocumentReceipt.attempted)
            .distinct(OCRDocumentReceipt.step_id).where(OCRDocumentReceipt.step_id.in_(ocr))
            .order_by(OCRDocumentReceipt.step_id, OCRDocumentReceipt.created_at.desc()))}
    codes = {step_id: code for step_id, code in session.execute(
        select(AIModelUsageEvent.pipeline_step_id, AIModelUsageEvent.error_code).distinct(AIModelUsageEvent.pipeline_step_id)
        .where(AIModelUsageEvent.pipeline_step_id.in_(failed), AIModelUsageEvent.status == "failed")
        .order_by(AIModelUsageEvent.pipeline_step_id, AIModelUsageEvent.created_at.desc()))} if failed else {}
    return StepFacts(by_id, snapshots, frozenset(usage), frozenset(step_id for step_id, paged in usage.items() if paged), codes, receipts)
