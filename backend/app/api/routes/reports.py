from __future__ import annotations

from app.db.models import OCRDocumentReceipt

import asyncio
import math
from dataclasses import dataclass
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import monotonic
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.api.blocking import run_blocking
from app.api.schemas import (
    ReportApprovalStatsResponse,
    ReportFilterOptionsResponse,
    ReportMetricCard,
    ReportProjectOption,
    ReportProjectRankingItem,
    ReportScopeOption,
    ReportSummaryResponse,
)
from app.core.csv_export import csv_row
from app.core.errors import AppError
from app.core.config import get_settings
from app.db.models import AIModel, AIModelUsageEvent, ApprovalRequest, ChatFeedbackEvent, ChatRecord, Document, DocumentVersionStation, DocumentReference, DocumentReferenceEvent, DocumentVersion, Notification, PipelineRun, PipelineRunStep, Project, ValidationRun, ValidationRunItem
from app.db.session import get_db
from app.domain.report_policy import ReportScopePolicy
from app.domain import approval_insights as _insights
from app.security.context import IdentityContext, get_identity_context
from app.services.audit import add_audit


router = APIRouter(prefix="/reports", tags=["reports"])

REPORT_PAGE_SIZE = 20
REPORT_SCOPES = {"owner_projects", "accessible", "reviewer", "system"}

REPORT_TOPICS = {
    "system_overview",
    "project_ranking",
    "project_reference_ranking",
    "document_reference_ranking",
    "owner_project_summary",
    "document_pipeline_metrics",
    "rag_quality_metrics",
    "validation_run_metrics",
    "model_usage_metrics",
    "alert_metrics",
}

TOPIC_COLUMNS: dict[str, list[str]] = {
    "system_overview": ["metric_key", "metric_value", "date_from", "date_to"],
    "project_ranking": ["rank", "project_id", "project_name", "document_count", "active_documents", "pipeline_runs", "qa_count", "validation_runs", "active_users_30d", "success_rate", "failure_rate"],
    "project_reference_ranking": ["rank", "source_project_id", "source_project", "reference_count", "target_project_count", "referenced_document_count", "new_references_30d", "pending_source_events", "quality_score"],
    "document_reference_ranking": ["rank", "source_document_id", "document_name", "source_project_id", "source_project", "reference_count", "target_project_count", "active_version", "last_source_update", "pending_sync_count", "qa_hit_count", "human_correct_rate"],
    "owner_project_summary": ["project_id", "project_name", "active_documents", "pending_manager_review", "pending_owner_review", "approved_unpublished", "inbound_references", "outbound_references", "no_answer_rate", "validation_pass_rate", "open_alerts"],
    "document_pipeline_metrics": ["project_id", "project_name", "pipeline_runs", "completed_runs", "failed_runs", "retry_count", "avg_pipeline_seconds", "p95_pipeline_seconds"],
    "rag_quality_metrics": ["project_id", "project_name", "qa_count", "no_answer_rate", "cited_answer_rate", "human_correct_rate", "needs_revision_rate"],
    "validation_run_metrics": ["project_id", "project_name", "validation_runs", "completed_runs", "failed_runs", "pass_rate", "failed_questions", "manual_review_count"],
    "model_usage_metrics": ["model_type", "ai_model_name", "provider", "project_name", "usage_purpose", "source_channel", "call_count", "success_count", "failure_count", "input_tokens", "output_tokens", "total_tokens", "embedding_tokens", "token_count_status", "native_pdf_documents", "ocr_pages", "page_count_status", "ocr_images", "image_count_status", "vector_count", "chunk_count", "avg_latency_ms", "p95_latency_ms", "provider_reported_cost", "estimated_cost", "currency", "cost_source", "error_rate"],
    "alert_metrics": ["level", "alert_type", "project_id", "project_name", "count", "oldest_at"],
}

HEADER_LABELS: dict[str, dict[str, dict[str, str]]] = {
    "zh": {
        "metric_key": "指標代碼",
        "metric_value": "指標值",
        "date_from": "起日",
        "date_to": "迄日",
        "rank": "排名",
        "project_id": "專案 ID",
        "project_name": "專案名稱",
        "document_count": "文件數",
        "active_documents": "活躍文件",
        "pipeline_runs": "Pipeline 次數",
        "qa_count": "問答次數",
        "validation_runs": "驗證批次數",
        "active_users_30d": "30 天活躍使用者",
        "success_rate": "成功率",
        "failure_rate": "失敗率",
        "source_project_id": "來源專案 ID",
        "source_project": "來源專案",
        "reference_count": "被引用次數",
        "target_project_count": "引用專案數",
        "referenced_document_count": "被引用文件數",
        "new_references_30d": "30 天新增引用",
        "pending_source_events": "待處理來源異動",
        "quality_score": "品質分數",
        "source_document_id": "來源文件 ID",
        "document_name": "文件名稱",
        "active_version": "Active version",
        "last_source_update": "最近來源更新時間",
        "pending_sync_count": "待同步數",
        "qa_hit_count": "問答命中數",
        "human_correct_rate": "人工正確率",
        "pending_manager_review": "待主管審核",
        "pending_owner_review": "待 Owner 審核",
        "approved_unpublished": "已核准未發布",
        "inbound_references": "被引用數",
        "outbound_references": "引用外部數",
        "no_answer_rate": "無答案率",
        "validation_pass_rate": "驗證通過率",
        "open_alerts": "未處理告警",
        "completed_runs": "完成次數",
        "failed_runs": "失敗次數",
        "retry_count": "重試次數",
        "avg_pipeline_seconds": "平均 Pipeline 秒數",
        "p95_pipeline_seconds": "P95 Pipeline 秒數",
        "cited_answer_rate": "有引用率",
        "needs_revision_rate": "需修正率",
        "pass_rate": "通過率",
        "failed_questions": "失敗題數",
        "manual_review_count": "待人工檢視",
        "provider": "Provider",
        "ai_model_name": "模型名稱",
        "model_name": "模型名稱",
        "model_type": "模型類型",
        "token_count": "Token 數",
        "call_count": "呼叫次數",
        "success_count": "成功次數",
        "failure_count": "失敗次數",
        "input_tokens": "Input Token",
        "output_tokens": "Output Token",
        "total_tokens": "總 Token",
        "embedding_tokens": "Embedding Token",
        "token_count_status": "Token 用量完整性",
        "native_pdf_documents": "PDF 辨識文件數",
        "page_count_status": "頁數完整性",
        "image_count_status": "圖片計數完整性",
        "ocr_pages": "已知辨識頁數",
        "ocr_images": "OCR 影像數",
        "vector_count": "向量數",
        "chunk_count": "切片數",
        "usage_purpose": "用途",
        "source_channel": "來源管道",
        "provider_reported_cost": "官方成本",
        "estimated_cost": "估算成本",
        "currency": "幣別",
        "cost_source": "成本來源",
        "p95_latency_ms": "P95 latency ms",
        "error_rate": "錯誤率",
        "avg_latency_ms": "平均 latency ms",
        "level": "等級",
        "alert_type": "告警類型",
        "count": "數量",
        "oldest_at": "最早時間",
    },
    "en": {
        "metric_key": "Metric Key",
        "metric_value": "Metric Value",
        "date_from": "Date From",
        "date_to": "Date To",
        "rank": "Rank",
        "project_id": "Project ID",
        "project_name": "Project Name",
        "document_count": "Documents",
        "active_documents": "Active Documents",
        "pipeline_runs": "Pipeline Runs",
        "qa_count": "Chat Queries",
        "validation_runs": "Validation Runs",
        "active_users_30d": "Active Users 30d",
        "success_rate": "Success Rate",
        "failure_rate": "Failure Rate",
        "source_project_id": "Source Project ID",
        "source_project": "Source Project",
        "reference_count": "Reference Count",
        "target_project_count": "Target Projects",
        "referenced_document_count": "Referenced Documents",
        "new_references_30d": "New References 30d",
        "pending_source_events": "Pending Source Events",
        "quality_score": "Quality Score",
        "source_document_id": "Source Document ID",
        "document_name": "Document Name",
        "active_version": "Active Version",
        "last_source_update": "Last Source Update",
        "pending_sync_count": "Pending Sync Count",
        "qa_hit_count": "Q&A Hits",
        "human_correct_rate": "Human Correct Rate",
        "pending_manager_review": "Pending Manager Review",
        "pending_owner_review": "Pending Owner Review",
        "approved_unpublished": "Approved Unpublished",
        "inbound_references": "Inbound References",
        "outbound_references": "Outbound References",
        "no_answer_rate": "No-answer Rate",
        "validation_pass_rate": "Validation Pass Rate",
        "open_alerts": "Open Alerts",
        "completed_runs": "Completed Runs",
        "failed_runs": "Failed Runs",
        "retry_count": "Retry Count",
        "avg_pipeline_seconds": "Average Pipeline Seconds",
        "p95_pipeline_seconds": "P95 Pipeline Seconds",
        "cited_answer_rate": "Cited Answer Rate",
        "needs_revision_rate": "Needs Revision Rate",
        "pass_rate": "Pass Rate",
        "failed_questions": "Failed Questions",
        "manual_review_count": "Manual Review Count",
        "provider": "Provider",
        "ai_model_name": "Model Name",
        "model_name": "Model Name",
        "model_type": "Model Type",
        "token_count": "Token Count",
        "call_count": "Call Count",
        "success_count": "Success Count",
        "failure_count": "Failure Count",
        "input_tokens": "Input Tokens",
        "output_tokens": "Output Tokens",
        "total_tokens": "Total Tokens",
        "embedding_tokens": "Embedding Tokens",
        "token_count_status": "Token usage status",
        "native_pdf_documents": "Native PDF documents",
        "page_count_status": "Page count status",
        "image_count_status": "Image count status",
        "ocr_pages": "Known recognized pages",
        "ocr_images": "OCR Images",
        "vector_count": "Vector Count",
        "chunk_count": "Chunk Count",
        "usage_purpose": "Usage Purpose",
        "source_channel": "Source Channel",
        "provider_reported_cost": "Provider-reported Cost",
        "estimated_cost": "Estimated Cost",
        "currency": "Currency",
        "cost_source": "Cost Source",
        "p95_latency_ms": "P95 Latency ms",
        "error_rate": "Error Rate",
        "avg_latency_ms": "Average Latency ms",
        "level": "Level",
        "alert_type": "Alert Type",
        "count": "Count",
        "oldest_at": "Oldest At",
    },
}


@router.get("/filter-options", response_model=ReportFilterOptionsResponse)
def get_report_filter_options(
    scope: str = Query(default="owner_projects", max_length=32),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ReportFilterOptionsResponse:
    policy = ReportScopePolicy(session, context)
    scope = _validated_scope(scope)
    decision = policy.decide(scope=scope, project_id=None)
    scope_sets = policy.scopes
    selected_ids = decision.project_ids
    projects = _projects(session, selected_ids)
    return ReportFilterOptionsResponse(
        selected_scope=scope,
        scopes=[
            ReportScopeOption(value=value, project_count=_scope_project_count(session, project_ids))
            for value, project_ids in scope_sets.items()
        ],
        projects=[ReportProjectOption(id=project.id, name=project.name) for project in projects],
    )


@router.get("/summary", response_model=ReportSummaryResponse)
def get_report_summary(
    topic: str = Query(default="system_overview", max_length=80),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    project_id: UUID | None = None,
    scope: str | None = Query(default=None, max_length=32),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=REPORT_PAGE_SIZE, ge=REPORT_PAGE_SIZE, le=REPORT_PAGE_SIZE),
    limit: int | None = Query(default=None, ge=1, le=500, deprecated=True),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
    model_type: str | None = Query(default=None, max_length=32),
    usage_purpose: str | None = Query(default=None, max_length=64),
    source_channel: str | None = Query(default=None, max_length=64),
    usage_status: str | None = Query(default=None, max_length=32),
) -> ReportSummaryResponse:
    policy = ReportScopePolicy(session, context)
    topic = _validated_topic(topic)
    decision = policy.decide(scope=scope, project_id=project_id, topic=topic)
    scope = decision.scope
    _validate_date_range(date_from, date_to)
    scoped_project_ids = decision.project_ids
    metrics = _summary_metrics(session, scoped_project_ids, date_from, date_to)
    rows, total_rows = _topic_page(
        session,
        topic=topic,
        project_ids=scoped_project_ids,
        date_from=date_from,
        date_to=date_to,
        offset=(page - 1) * page_size,
        limit=page_size,
        model_filters=ReportModelFilters(
            model_type=model_type,
            usage_purpose=usage_purpose,
            source_channel=source_channel,
            usage_status=usage_status,
        ),
    )
    total_pages = math.ceil(total_rows / page_size) if total_rows else 0
    if page > 1 and (total_pages == 0 or page > total_pages):
        raise AppError(
            "report_page_out_of_range",
            "Requested report page is outside the available result set",
            status_code=422,
            details={"page": page, "total_pages": total_pages},
        )
    return ReportSummaryResponse(
        topic=topic,
        date_from=date_from,
        date_to=date_to,
        project_id=project_id,
        scope=scope,
        page=page,
        page_size=page_size,
        total_rows=total_rows,
        total_pages=total_pages,
        metrics=metrics,
        project_rankings=_project_rankings(session, scoped_project_ids, date_from, date_to, 100),
        columns=TOPIC_COLUMNS[topic],
        rows=rows,
        status="live" if rows else "empty",
        partial_reasons=[],
    )


@router.get("/approval-stats", response_model=ReportApprovalStatsResponse)
def get_report_approval_stats(
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    project_id: UUID | None = None,
    scope: str | None = Query(default=None, max_length=32),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ReportApprovalStatsResponse:
    """CHG-495 UIRD-API-003: decisions completed in the report scope; default window is the last 8 weeks."""
    policy = ReportScopePolicy(session, context)
    decision = policy.decide(scope=scope, project_id=project_id)
    _validate_date_range(date_from, date_to)
    # A date without an offset (as /reports/summary accepts) is read as UTC, so week buckets stay comparable.
    date_from, date_to = (value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value for value in (date_from, date_to))
    window_to = date_to or datetime.now(UTC)
    window_from = date_from or (window_to - APPROVAL_STATS_DEFAULT_WINDOW)
    stats = _insights.decision_stats(session, decision.project_ids, window_from, window_to)
    return ReportApprovalStatsResponse(scope=decision.scope, project_id=project_id, date_from=window_from, date_to=window_to, **stats)


@router.get("/export.csv", response_model=None)
def export_report_csv(
    request: Request,
    topic: str = Query(default="system_overview", max_length=80),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    project_id: UUID | None = None,
    scope: str | None = Query(default=None, max_length=32),
    locale: str = Query(default="zh-TW", max_length=16),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
    model_type: str | None = Query(default=None, max_length=32),
    usage_purpose: str | None = Query(default=None, max_length=64),
    source_channel: str | None = Query(default=None, max_length=64),
    usage_status: str | None = Query(default=None, max_length=32),
) -> StreamingResponse:
    policy = ReportScopePolicy(session, context)
    topic = _validated_topic(topic)
    decision = policy.decide(scope=scope, project_id=project_id, topic=topic)
    scope = decision.scope
    _validate_date_range(date_from, date_to)
    scoped_project_ids = decision.project_ids
    settings = get_settings()
    model_filters = ReportModelFilters(
        model_type=model_type,
        usage_purpose=usage_purpose,
        source_channel=source_channel,
        usage_status=usage_status,
    )
    columns = TOPIC_COLUMNS[topic]
    headers = _localized_headers(locale, columns)
    export_id = uuid4()
    started_at = datetime.now(UTC)
    started_monotonic = monotonic()
    add_audit(
        session,
        actor_user_id=context.user_id,
        action="report.csv.export.started",
        resource_type="report",
        resource_id=project_id,
        result="started",
        request_id=request.state.request_id,
        summary={
            "export_id": str(export_id),
            "topic": topic,
            "scope": scope,
            "date_from": date_from.isoformat() if date_from else None,
            "date_to": date_to.isoformat() if date_to else None,
            "project_id": str(project_id) if project_id else None,
            "locale": locale,
            "batch_size": settings.report_export_batch_size,
            "timeout_seconds": settings.report_export_timeout_seconds,
            "started_at": started_at.isoformat(),
        },
    )
    session.commit()
    _set_report_statement_timeout(
        session,
        settings.report_export_timeout_seconds,
    )
    batches = _iter_topic_batches(
        session,
        topic=topic,
        project_ids=scoped_project_ids,
        date_from=date_from,
        date_to=date_to,
        batch_size=settings.report_export_batch_size,
        model_filters=model_filters,
    )
    try:
        first_batch = next(batches)
    except StopIteration:
        first_batch = []
    except Exception:
        batches.close()
        session.rollback()
        add_audit(
            session,
            actor_user_id=context.user_id,
            action="report.csv.export.failed",
            resource_type="report",
            resource_id=project_id,
            result="failed",
            request_id=request.state.request_id,
            summary={
                "export_id": str(export_id),
                "topic": topic,
                "scope": scope,
                "project_id": str(project_id) if project_id else None,
                "row_count": 0,
                "error_code": "report_export_query_failed",
                "started_at": started_at.isoformat(),
                "completed_at": datetime.now(UTC).isoformat(),
            },
        )
        session.commit()
        raise
    filename = _report_filename(topic, date_from, date_to)

    async def stream_rows():
        row_count = 0
        result = "completed"
        error_code: str | None = None
        deadline = started_monotonic + settings.report_export_timeout_seconds
        try:
            yield "\ufeff" + _report_csv_row(headers)
            current_batch = first_batch
            while True:
                if monotonic() >= deadline:
                    result = "failed"
                    error_code = "report_export_timeout"
                    raise TimeoutError("report export exceeded its configured timeout")
                if await request.is_disconnected():
                    result = "cancelled"
                    error_code = "client_disconnected"
                    raise asyncio.CancelledError
                for row in current_batch:
                    yield _report_csv_row(
                        [_csv_value(_report_count_value(row, column, locale) if topic == "model_usage_metrics" else row.get(column)) for column in columns]
                    )
                    row_count += 1
                # CHG-527 ASYNCDB527-001: the next batch is read in the thread pool, not on the event loop.
                current_batch = await run_blocking(next, batches, None)
                if current_batch is None:
                    break
        except asyncio.CancelledError:
            result = "cancelled"
            error_code = error_code or "client_disconnected"
            raise
        except GeneratorExit:
            result = "cancelled"
            error_code = "transport_closed"
            raise
        except Exception:
            result = "failed"
            error_code = error_code or "report_export_transport_failed"
            raise
        finally:
            await run_blocking(_finish_export, result, error_code, row_count)  # CHG-527 ASYNCDB527-001

    def _finish_export(result: str, error_code: str | None, row_count: int) -> None:
        batches.close()
        session.rollback()
        completed_at = datetime.now(UTC)
        add_audit(
            session,
            actor_user_id=context.user_id,
            action=f"report.csv.export.{result}",
            resource_type="report",
            resource_id=project_id,
            result=result,
            request_id=request.state.request_id,
            summary={
                "export_id": str(export_id),
                "topic": topic,
                "scope": scope,
                "project_id": str(project_id) if project_id else None,
                "row_count": row_count,
                "error_code": error_code,
                "started_at": started_at.isoformat(),
                "completed_at": completed_at.isoformat(),
                "duration_ms": max(
                    0,
                    int((completed_at - started_at).total_seconds() * 1000),
                ),
            },
        )
        session.commit()

    return StreamingResponse(
        stream_rows(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-NomoSmart-Export-Id": str(export_id),
        },
    )


def _validated_topic(topic: str) -> str:
    normalized = topic.strip()
    if normalized not in REPORT_TOPICS:
        raise AppError("report_topic_unsupported", "Report topic is not supported", status_code=422, details={"topic": topic})
    return normalized


def _validated_scope(scope: str) -> str:
    normalized = scope.strip().lower()
    if normalized not in REPORT_SCOPES:
        raise AppError("report_scope_unsupported", "Report scope is not supported", status_code=422, details={"scope": scope})
    return normalized


def _validate_date_range(date_from: datetime | None, date_to: datetime | None) -> None:
    if date_from and date_to and date_from > date_to:
        raise AppError("report_date_range_invalid", "date_from must be before date_to", status_code=422)


def _scope_project_count(session: Session, project_ids: set[UUID] | None) -> int:
    statement = select(func.count()).select_from(Project)
    if project_ids is not None:
        statement = statement.where(Project.id.in_(project_ids))
    return int(session.scalar(statement) or 0)


def _summary_metrics(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None) -> list[ReportMetricCard]:
    original_from, original_to = date_from, date_to
    # CHG-524 QBATCH524-006: the full-range chat figures in one query.
    chat_count, citation_count, avg_latency = session.execute(_chat_filters(select(
        func.count(ChatRecord.id),
        func.coalesce(func.sum(func.jsonb_array_length(ChatRecord.reference_docs)), 0),
        func.avg(ChatRecord.latency_ms),
    ), project_ids, date_from, date_to)).one()
    chat_count, citation_count = int(chat_count or 0), int(citation_count or 0)
    avg_latency = float(avg_latency) if avg_latency is not None else None
    validation_count = _count_validation_runs(session, project_ids, date_from, date_to)
    cards = [
        ReportMetricCard(key="chat_count", label="Chat Queries", value=chat_count),
        ReportMetricCard(key="validation_run_count", label="Validation Runs", value=validation_count),
        ReportMetricCard(key="citation_count", label="Citations", value=citation_count),
        ReportMetricCard(key="avg_latency_ms", label="Average Latency", value=round(avg_latency or 0, 2), unit="ms"),
        ReportMetricCard(key="pipeline_running_count", label="Processing", value=_count_processing_versions(session, project_ids)),
    ]
    # FIX493-001: import success rate of finished extraction runs; without finished runs there is no rate (UI shows "—").
    if date_from is None and date_to is None:
        date_from = datetime.now(UTC) - HOME_SUCCESS_RATE_WINDOW
    completed, failed = _count_finished_imports(session, project_ids, date_from, date_to)
    if completed + failed:
        cards.append(ReportMetricCard(key="success_rate", label="Success Rate", value=_rate(completed, completed + failed)))
    cards.extend(_redesign_cards(session, project_ids, original_from, original_to))
    return cards


APPROVAL_STATS_DEFAULT_WINDOW = timedelta(weeks=8)


def _recent_window(date_from: datetime | None, date_to: datetime | None) -> tuple[datetime, datetime]:
    """CHG-495 D495-11: the report date range, or the last 7 days when it is open-ended."""
    window_to = date_to or datetime.now(UTC)
    return date_from or (window_to - HOME_SUCCESS_RATE_WINDOW), window_to


def _redesign_cards(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None) -> list[ReportMetricCard]:
    """CHG-495 UIRD-API-001/003/006: home and report cards added for the redesign (additive keys)."""
    window_from, window_to = _recent_window(date_from, date_to)
    previous_from = window_from - (window_to - window_from)
    cards = [
        ReportMetricCard(key="published_document_count", label="Published Documents", value=_count_published_documents(session, project_ids)),
        ReportMetricCard(key="published_document_new_count", label="Newly Published Documents",
                         value=_count_first_published(session, project_ids, window_from, window_to)),
        ReportMetricCard(key="new_document_count", label="New Documents", value=_count_new_documents(session, project_ids, window_from, window_to)),
        ReportMetricCard(key="new_document_previous_count", label="New Documents (Previous Period)",
                         value=_count_new_documents(session, project_ids, previous_from, window_from, include_end=False)),
    ]
    chats, cited = _recent_chats(session, project_ids, window_from, window_to)
    cards.append(ReportMetricCard(key="recent_chat_count", label="Chat Queries (Period)", value=chats))
    if chats:
        cards.append(ReportMetricCard(key="recent_cited_chat_rate", label="Cited Answer Rate (Period)", value=_rate(cited, chats)))
    for station, count in _station_document_counts(session, project_ids).items():
        cards.append(ReportMetricCard(key=f"station_{station}_document_count", label=f"Station {station} Documents", value=count))
    # CHG-497 FEED497-001: Public API end-user feedback; without feedback in the period there is no rate (UI shows "—").
    good, bad = _public_feedback_counts(session, project_ids, window_from, window_to)
    if good + bad:
        cards.append(ReportMetricCard(key="public_feedback_positive_rate", label="Positive Feedback Rate", value=_rate(good, good + bad)))
        cards.append(ReportMetricCard(key="public_feedback_count", label="Feedback Responses", value=good + bad))
    return cards


def _public_feedback_counts(session: Session, project_ids: set[UUID] | None, date_from: datetime, date_to: datetime) -> tuple[int, int]:
    """Latest good/bad feedback per Public API response given in the period (D497-03)."""
    ranked = select(
        ChatFeedbackEvent.feedback_value.label("value"),
        func.row_number().over(partition_by=ChatFeedbackEvent.public_response_id,
                               order_by=(ChatFeedbackEvent.created_at.desc(), ChatFeedbackEvent.id.desc())).label("rank"),
    ).where(ChatFeedbackEvent.source == "api", ChatFeedbackEvent.public_response_id.is_not(None),
            ChatFeedbackEvent.feedback_value.in_(("good", "bad")))
    ranked = _project_date_filters(ranked, ChatFeedbackEvent, ChatFeedbackEvent.created_at, project_ids, date_from, date_to).subquery()
    good, bad = session.execute(select(func.count().filter(ranked.c.value == "good"), func.count().filter(ranked.c.value == "bad"))
                                .where(ranked.c.rank == 1)).one()
    return int(good or 0), int(bad or 0)


def _live_document_filters(query, project_ids: set[UUID] | None):
    query = query.where(Document.is_deleted.is_(False))
    if project_ids is not None:
        query = query.where(Document.project_id.in_(project_ids))
    return query


def _count_published_documents(session: Session, project_ids: set[UUID] | None) -> int:
    query = _live_document_filters(select(func.count(Document.id)).where(Document.status == "active"), project_ids)
    return int(session.scalar(query) or 0)


def _count_first_published(session: Session, project_ids: set[UUID] | None, date_from: datetime, date_to: datetime) -> int:
    """Published documents whose first publication falls in the window (republishing does not count again)."""
    first = (
        select(DocumentVersion.document_id, func.min(DocumentVersion.published_at).label("first_published_at"))
        .where(DocumentVersion.published_at.is_not(None))
        .group_by(DocumentVersion.document_id)
        .subquery()
    )
    query = _live_document_filters(
        select(func.count(Document.id)).join(first, first.c.document_id == Document.id).where(
            Document.status == "active", first.c.first_published_at >= date_from, first.c.first_published_at <= date_to),
        project_ids)
    return int(session.scalar(query) or 0)


def _count_new_documents(session: Session, project_ids: set[UUID] | None, date_from: datetime, date_to: datetime, *, include_end: bool = True) -> int:
    end = Document.created_at <= date_to if include_end else Document.created_at < date_to
    query = _live_document_filters(select(func.count(Document.id)).where(Document.created_at >= date_from, end), project_ids)
    return int(session.scalar(query) or 0)


def _recent_chats(session: Session, project_ids: set[UUID] | None, date_from: datetime, date_to: datetime) -> tuple[int, int]:
    query = _chat_filters(
        select(func.count(), func.count().filter(func.jsonb_array_length(ChatRecord.reference_docs) > 0)), project_ids, date_from, date_to)
    total, cited = session.execute(query).one()
    return int(total or 0), int(cited or 0)


def _station_document_counts(session: Session, project_ids: set[UUID] | None) -> dict[int, int]:
    """Versions waiting at each extraction station: stations 1-3 by their lowest ready station, 4 when ready to submit."""
    current = (
        select(DocumentVersionStation.document_version_id, func.min(DocumentVersionStation.station).label("station"))
        .join(DocumentVersion, DocumentVersion.id == DocumentVersionStation.document_version_id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(DocumentVersionStation.status == "ready", DocumentVersion.status == "awaiting_confirmation", Document.is_deleted.is_(False))
    )
    if project_ids is not None:
        current = current.where(DocumentVersion.project_id.in_(project_ids))
    current = current.group_by(DocumentVersionStation.document_version_id).subquery()
    counts = {station: 0 for station in (1, 2, 3, 4)}
    for station, count in session.execute(select(current.c.station, func.count()).group_by(current.c.station)):
        if station in counts:
            counts[station] = int(count)
    ready = select(func.count(DocumentVersion.id)).join(Document, Document.id == DocumentVersion.document_id).where(
        DocumentVersion.status == "submission_ready", Document.is_deleted.is_(False))
    if project_ids is not None:
        ready = ready.where(DocumentVersion.project_id.in_(project_ids))
    counts[4] += int(session.scalar(ready) or 0)
    return counts


HOME_SUCCESS_RATE_WINDOW = timedelta(days=7)
ACTIVE_PIPELINE_STATUSES = ("queued", "running", "waiting_action")


def _count_processing_versions(session: Session, project_ids: set[UUID] | None) -> int:
    """FIX493-001: document versions with an unfinished pipeline run (current state, not date-filtered)."""
    query = select(func.count(func.distinct(PipelineRun.document_version_id))).where(
        PipelineRun.status.in_(ACTIVE_PIPELINE_STATUSES), PipelineRun.document_version_id.is_not(None)
    )
    return int(session.scalar(_project_date_filters(query, PipelineRun, PipelineRun.created_at, project_ids, None, None)) or 0)


def _count_finished_imports(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None) -> tuple[int, int]:
    query = select(
        func.count().filter(PipelineRun.status == "completed"),
        func.count().filter(PipelineRun.status == "failed"),
    ).where(PipelineRun.run_type == "document_extraction")
    completed, failed = session.execute(_project_date_filters(query, PipelineRun, PipelineRun.created_at, project_ids, date_from, date_to)).one()
    return int(completed or 0), int(failed or 0)


def _topic_rows(session: Session, topic: str, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int) -> list[dict]:
    builders: dict[str, Callable[[Session, set[UUID] | None, datetime | None, datetime | None, int], list[dict]]] = {
        "system_overview": _system_overview_rows,
        "project_ranking": _project_ranking_rows,
        "project_reference_ranking": _project_reference_rows,
        "document_reference_ranking": _document_reference_rows,
        "owner_project_summary": _owner_project_rows,
        "document_pipeline_metrics": _pipeline_rows,
        "rag_quality_metrics": _rag_quality_rows,
        "validation_run_metrics": _validation_rows,
        "model_usage_metrics": _model_usage_rows,
        "alert_metrics": _alert_rows,
    }
    return builders[topic](session, project_ids, date_from, date_to, limit)


@dataclass(frozen=True)
class ReportModelFilters:
    model_type: str | None = None
    usage_purpose: str | None = None
    source_channel: str | None = None
    usage_status: str | None = None


PROJECT_ROW_TOPICS = {
    "project_ranking",
    "owner_project_summary",
    "document_pipeline_metrics",
    "rag_quality_metrics",
    "validation_run_metrics",
}


def _topic_page(
    session: Session,
    *,
    topic: str,
    project_ids: set[UUID] | None,
    date_from: datetime | None,
    date_to: datetime | None,
    offset: int,
    limit: int,
    model_filters: ReportModelFilters,
) -> tuple[list[dict], int]:
    if topic == "system_overview":
        rows = _system_overview_rows(
            session,
            project_ids,
            date_from,
            date_to,
            limit,
        )
        return rows[offset : offset + limit], len(rows)
    if topic in PROJECT_ROW_TOPICS:
        statement = _project_report_statement(
            topic,
            project_ids,
            date_from,
            date_to,
        )
        projects = list(session.scalars(statement.offset(offset).limit(limit)))
        rows = _project_batch_rows(
            session,
            topic,
            projects,
            date_from,
            date_to,
            rank_offset=offset,
        )
        return rows, _scope_project_count(session, project_ids)
    if topic == "project_reference_ranking":
        statement = _project_reference_group_statement(
            project_ids,
            date_from,
            date_to,
        )
        total = _group_count(session, statement)
        rows = _project_reference_mappings(
            session,
            list(session.execute(statement.offset(offset).limit(limit))),
            date_from,
            date_to,
            first_rank=offset + 1,
        )
        return rows, total
    if topic == "document_reference_ranking":
        statement = _document_reference_group_statement(
            project_ids,
            date_from,
            date_to,
        )
        total = _group_count(session, statement)
        rows = _document_reference_mappings(
            session,
            list(session.execute(statement.offset(offset).limit(limit))),
            date_from,
            date_to,
            first_rank=offset + 1,
        )
        return rows, total
    if topic == "model_usage_metrics":
        statement = _model_usage_statement(
            project_ids,
            date_from,
            date_to,
            model_type=model_filters.model_type,
            usage_purpose=model_filters.usage_purpose,
            source_channel=model_filters.source_channel,
            usage_status=model_filters.usage_status,
        )
        total = _group_count(session, statement)
        rows = [
            _model_usage_mapping(row)
            for row in session.execute(statement.offset(offset).limit(limit))
        ]
        return rows, total
    if topic == "alert_metrics":
        statement = _alert_group_statement(project_ids, date_from, date_to)
        total = _group_count(session, statement)
        rows = _alert_mappings(session, list(session.execute(statement.offset(offset).limit(limit))))
        return rows, total
    raise AppError(
        "report_topic_unsupported",
        "Report topic does not have a bounded query adapter",
        status_code=422,
    )


def _iter_topic_batches(
    session: Session,
    *,
    topic: str,
    project_ids: set[UUID] | None,
    date_from: datetime | None,
    date_to: datetime | None,
    batch_size: int,
    model_filters: ReportModelFilters,
):
    if topic == "system_overview":
        rows = _system_overview_rows(
            session,
            project_ids,
            date_from,
            date_to,
            batch_size,
        )
        if rows:
            yield rows
        return
    if topic in PROJECT_ROW_TOPICS:
        result = session.scalars(
            _project_report_statement(
                topic,
                project_ids,
                date_from,
                date_to,
            ).execution_options(
                stream_results=True,
                yield_per=batch_size,
                max_row_buffer=batch_size,
            )
        )
        rank_offset = 0
        try:
            for projects in result.partitions(batch_size):
                rows = _project_batch_rows(
                    session,
                    topic,
                    list(projects),
                    date_from,
                    date_to,
                    rank_offset=rank_offset,
                )
                rank_offset += len(rows)
                if rows:
                    yield rows
        finally:
            result.close()
        return
    if topic == "project_reference_ranking":
        statement = _project_reference_group_statement(
            project_ids,
            date_from,
            date_to,
        )
        mapper = lambda rows, first_rank: _project_reference_mappings(
            session,
            rows,
            date_from,
            date_to,
            first_rank=first_rank,
        )
    elif topic == "document_reference_ranking":
        statement = _document_reference_group_statement(
            project_ids,
            date_from,
            date_to,
        )
        mapper = lambda rows, first_rank: _document_reference_mappings(
            session,
            rows,
            date_from,
            date_to,
            first_rank=first_rank,
        )
    elif topic == "model_usage_metrics":
        statement = _model_usage_statement(
            project_ids,
            date_from,
            date_to,
            model_type=model_filters.model_type,
            usage_purpose=model_filters.usage_purpose,
            source_channel=model_filters.source_channel,
            usage_status=model_filters.usage_status,
        )
        mapper = lambda rows, _first_rank: [_model_usage_mapping(row) for row in rows]
    elif topic == "alert_metrics":
        statement = _alert_group_statement(project_ids, date_from, date_to)
        mapper = lambda rows, _first_rank: _alert_mappings(session, rows)
    else:
        raise AppError(
            "report_topic_unsupported",
            "Report topic does not have a bounded export adapter",
            status_code=422,
        )
    result = session.execute(
        statement.execution_options(
            stream_results=True,
            yield_per=batch_size,
            max_row_buffer=batch_size,
        )
    )
    rank = 0
    try:
        for partition in result.partitions(batch_size):
            rows = mapper(list(partition), rank + 1)
            rank += len(rows)
            if rows:
                yield rows
    finally:
        result.close()


def _group_count(session: Session, statement) -> int:
    return int(
        session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        or 0
    )


def _set_report_statement_timeout(session: Session, timeout_seconds: int) -> None:
    if session.get_bind().dialect.name != "postgresql":
        return
    session.scalar(
        select(
            func.set_config(
                "statement_timeout",
                str(timeout_seconds * 1000),
                True,
            )
        )
    )


def _project_report_statement(
    topic: str,
    project_ids: set[UUID] | None,
    date_from: datetime | None,
    date_to: datetime | None,
):
    statement = select(Project)
    if project_ids is not None:
        statement = statement.where(Project.id.in_(project_ids))
    if topic != "project_ranking":
        return statement.order_by(Project.name, Project.id)
    chat_count = _correlated_project_count(
        ChatRecord,
        ChatRecord.created_at,
        date_from,
        date_to,
    )
    validation_count = _correlated_project_count(
        ValidationRun,
        ValidationRun.created_at,
        date_from,
        date_to,
    )
    pipeline_count = _correlated_project_count(
        PipelineRun,
        PipelineRun.created_at,
        date_from,
        date_to,
    )
    return statement.order_by(
        chat_count.desc(),
        validation_count.desc(),
        pipeline_count.desc(),
        Project.id,
    )


def _correlated_project_count(
    model,
    date_column,
    date_from: datetime | None,
    date_to: datetime | None,
):
    statement = select(func.count()).select_from(model).where(
        model.project_id == Project.id
    )
    if date_from is not None:
        statement = statement.where(date_column >= date_from)
    if date_to is not None:
        statement = statement.where(date_column <= date_to)
    return statement.correlate(Project).scalar_subquery()


def _project_batch_rows(
    session: Session,
    topic: str,
    projects: list[Project],
    date_from: datetime | None,
    date_to: datetime | None,
    *,
    rank_offset: int,
) -> list[dict]:
    if not projects:
        return []
    project_ids = {project.id for project in projects}
    rows = _topic_rows(
        session,
        topic,
        project_ids,
        date_from,
        date_to,
        len(projects),
    )
    order = {project.id: index for index, project in enumerate(projects)}
    rows.sort(
        key=lambda row: order.get(
            row.get("project_id"),
            len(order),
        )
    )
    if topic == "project_ranking":
        for index, row in enumerate(rows, start=rank_offset + 1):
            row["rank"] = index
    return rows


def _reference_scope_filter(statement, project_ids: set[UUID] | None):
    if project_ids is not None:
        statement = statement.where(
            DocumentReference.source_project_id.in_(project_ids)
        )
    return statement


def _reference_date_filter(
    statement,
    date_from: datetime | None,
    date_to: datetime | None,
):
    statement = statement.where(DocumentReference.status == "active")
    if date_from is not None:
        statement = statement.where(DocumentReference.created_at >= date_from)
    if date_to is not None:
        statement = statement.where(DocumentReference.created_at <= date_to)
    return statement


def _project_reference_group_statement(
    project_ids: set[UUID] | None,
    date_from: datetime | None,
    date_to: datetime | None,
):
    statement = select(
        DocumentReference.source_project_id.label("source_project_id"),
        func.max(DocumentReference.source_project_name_snapshot).label(
            "source_project"
        ),
        func.count(DocumentReference.id).label("reference_count"),
        func.count(func.distinct(DocumentReference.target_project_id)).label(
            "target_project_count"
        ),
        func.count(func.distinct(DocumentReference.source_document_id)).label(
            "referenced_document_count"
        ),
    )
    statement = _reference_scope_filter(statement, project_ids)
    statement = _reference_date_filter(statement, date_from, date_to)
    return statement.group_by(DocumentReference.source_project_id).order_by(
        func.count(DocumentReference.id).desc(),
        DocumentReference.source_project_id,
    )


def _project_reference_mappings(
    session: Session,
    rows: list,
    date_from: datetime | None,
    date_to: datetime | None,
    *,
    first_rank: int,
) -> list[dict]:
    """CHG-524 QBATCH524-006: one grouped query for the pending source events of a page or export batch."""
    pending_by_project = _grouped_reference_events(session, {row._mapping["source_project_id"] for row in rows}, date_from, date_to)
    result = []
    for rank, row in enumerate(rows, start=first_rank):
        mapping = row._mapping
        pending = int(pending_by_project.get(mapping["source_project_id"], 0))
        result.append({
            "rank": rank,
            "source_project_id": mapping["source_project_id"],
            "source_project": mapping["source_project"],
            "reference_count": int(mapping["reference_count"]),
            "target_project_count": int(mapping["target_project_count"]),
            "referenced_document_count": int(
                mapping["referenced_document_count"]
            ),
            "new_references_30d": int(mapping["reference_count"]),
            "pending_source_events": pending,
            "quality_score": max(0, 100 - pending * 5),
        })
    return result


def _document_reference_group_statement(
    project_ids: set[UUID] | None,
    date_from: datetime | None,
    date_to: datetime | None,
):
    statement = select(
        DocumentReference.source_document_id.label("source_document_id"),
        func.max(DocumentReference.source_document_name_snapshot).label(
            "document_name"
        ),
        DocumentReference.source_project_id.label("source_project_id"),
        func.max(DocumentReference.source_project_name_snapshot).label(
            "source_project"
        ),
        func.count(DocumentReference.id).label("reference_count"),
        func.count(func.distinct(DocumentReference.target_project_id)).label(
            "target_project_count"
        ),
    )
    statement = _reference_scope_filter(statement, project_ids)
    statement = _reference_date_filter(statement, date_from, date_to)
    return statement.group_by(
        DocumentReference.source_document_id,
        DocumentReference.source_project_id,
    ).order_by(
        func.count(DocumentReference.id).desc(),
        DocumentReference.source_document_id,
    )


def _document_reference_mappings(
    session: Session,
    rows: list,
    date_from: datetime | None,
    date_to: datetime | None,
    *,
    first_rank: int,
) -> list[dict]:
    """CHG-524 QBATCH524-006: the active versions and per-project figures of a page or export batch, one query each."""
    keys = {(row._mapping["source_document_id"], row._mapping["source_project_id"]) for row in rows}
    project_ids = {project_id for _document_id, project_id in keys}
    latest_versions = {
        (version.document_id, version.project_id): version
        for version in session.scalars(
            select(DocumentVersion)
            .where(
                DocumentVersion.document_id.in_({document_id for document_id, _project_id in keys}),
                DocumentVersion.status == "active",
            )
            .distinct(DocumentVersion.document_id, DocumentVersion.project_id)
            .order_by(
                DocumentVersion.document_id,
                DocumentVersion.project_id,
                DocumentVersion.version_major.desc(),
                DocumentVersion.extraction_revision.desc(),
                DocumentVersion.id.desc(),
            )
        )
    } if keys else {}
    pending = _grouped_reference_events(session, project_ids, date_from, date_to)
    chats = _grouped_values(session, ChatRecord.project_id, project_ids, *_date_conditions(ChatRecord.created_at, date_from, date_to))
    correct_rates = _grouped_human_correct_rates(session, project_ids, date_from, date_to)
    result = []
    for rank, row in enumerate(rows, start=first_rank):
        mapping = row._mapping
        project_id = mapping["source_project_id"]
        document_id = mapping["source_document_id"]
        latest_version = latest_versions.get((document_id, project_id))
        result.append({
            "rank": rank,
            "source_document_id": document_id,
            "document_name": mapping["document_name"],
            "source_project_id": project_id,
            "source_project": mapping["source_project"],
            "reference_count": int(mapping["reference_count"]),
            "target_project_count": int(mapping["target_project_count"]),
            "active_version": latest_version.version_label if latest_version else None,
            "last_source_update": _iso(
                latest_version.updated_at if latest_version else None
            ),
            "pending_sync_count": int(pending.get(project_id, 0)),
            "qa_hit_count": int(chats.get(project_id, 0)),
            "human_correct_rate": correct_rates.get(project_id, _rate(0, 0)),
        })
    return result


def _alert_group_statement(
    project_ids: set[UUID] | None,
    date_from: datetime | None,
    date_to: datetime | None,
):
    severity_rank = func.max(
        case(
            (Notification.severity.in_(("critical", "high")), 3),
            (Notification.severity == "medium", 2),
            else_=1,
        )
    ).label("severity_rank")
    statement = select(
        Notification.notification_type.label("alert_type"),
        Notification.project_id.label("project_id"),
        func.count(Notification.id).label("count"),
        func.min(Notification.created_at).label("oldest_at"),
        severity_rank,
    ).where(Notification.resolved_at.is_(None))
    statement = _project_date_filters(
        statement,
        Notification,
        Notification.created_at,
        project_ids,
        date_from,
        date_to,
    )
    return statement.group_by(
        Notification.notification_type,
        Notification.project_id,
    ).order_by(
        func.count(Notification.id).desc(),
        Notification.notification_type,
        Notification.project_id.nulls_first(),
    )


def _alert_mappings(session: Session, rows: list) -> list[dict]:
    """CHG-524 QBATCH524-006: the projects of a page or export batch in one query."""
    project_ids = {row._mapping["project_id"] for row in rows if row._mapping["project_id"]}
    projects = {project.id: project for project in session.scalars(select(Project).where(Project.id.in_(project_ids)))} if project_ids else {}
    result = []
    for row in rows:
        mapping = row._mapping
        project_id = mapping["project_id"]
        project = projects.get(project_id) if project_id else None
        severity_rank = int(mapping["severity_rank"] or 1)
        result.append({
            "level": "high"
            if severity_rank >= 3
            else "medium"
            if severity_rank == 2
            else "low",
            "alert_type": mapping["alert_type"],
            "project_id": project_id,
            "project_name": project.name
            if project
            else "全系統"
            if project_id is None
            else "",
            "count": int(mapping["count"]),
            "oldest_at": _iso(mapping["oldest_at"]),
        })
    return result


def _date_conditions(date_column, date_from: datetime | None, date_to: datetime | None) -> list:
    conditions = []
    if date_from:
        conditions.append(date_column >= date_from)
    if date_to:
        conditions.append(date_column <= date_to)
    return conditions


def _grouped_values(session: Session, project_column, project_ids: set[UUID], *conditions, value=None) -> dict:
    """One GROUP BY query per metric instead of one query per project."""
    if not project_ids:
        return {}
    statement = (
        select(project_column, value if value is not None else func.count())
        .where(project_column.in_(project_ids), *conditions)
        .group_by(project_column)
    )
    return {project_id: result for project_id, result in session.execute(statement)}

def _projects(session: Session, project_ids: set[UUID] | None, limit: int | None = None) -> list[Project]:
    statement = select(Project)
    if project_ids is not None:
        statement = statement.where(Project.id.in_(project_ids))
    statement = statement.order_by(Project.name)
    if limit:
        statement = statement.limit(limit)
    return list(session.scalars(statement))


def _count_chats(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None) -> int:
    return _count_project_dated(session, ChatRecord, ChatRecord.created_at, project_ids, date_from, date_to)


def _count_validation_runs(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None) -> int:
    return _count_project_dated(session, ValidationRun, ValidationRun.created_at, project_ids, date_from, date_to)


def _count_project_dated(session: Session, model, date_column, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, status: str | None = None) -> int:
    query = select(func.count()).select_from(model)
    if project_ids is not None:
        query = query.where(model.project_id.in_(project_ids))
    if date_from:
        query = query.where(date_column >= date_from)
    if date_to:
        query = query.where(date_column <= date_to)
    if status and hasattr(model, "status"):
        query = query.where(model.status == status)
    return int(session.scalar(query) or 0)


def _chat_filters(query, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None):
    if project_ids is not None:
        query = query.where(ChatRecord.project_id.in_(project_ids))
    if date_from:
        query = query.where(ChatRecord.created_at >= date_from)
    if date_to:
        query = query.where(ChatRecord.created_at <= date_to)
    return query


def _system_overview_rows(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, _limit: int) -> list[dict]:
    # CHG-524 QBATCH524-006: validation runs and documents are each counted in one query.
    validation_query = select(func.count(ValidationRun.id), func.count(ValidationRun.id).filter(ValidationRun.status == "completed")).where(
        *_date_conditions(ValidationRun.created_at, date_from, date_to))
    if project_ids is not None:
        validation_query = validation_query.where(ValidationRun.project_id.in_(project_ids))
    validation_total, validation_completed = (int(value or 0) for value in session.execute(validation_query).one())
    document_query = select(
        func.count(Document.id),
        func.count(Document.id).filter(Document.status == "active", Document.is_deleted.is_(False)),
        func.count(Document.id).filter(Document.is_deleted.is_(True)),
    )
    if project_ids is not None:
        document_query = document_query.where(Document.project_id.in_(project_ids))
    document_count, active_documents, deleted_documents = (int(value or 0) for value in session.execute(document_query).one())
    chat_aggregates = _chat_filters(
        select(
            func.count(ChatRecord.id).label("chat_count"),
            func.sum(
                case(
                    (
                        (ChatRecord.answer.like("無法確認%"))
                        | (ChatRecord.evaluation == "needs_revision"),
                        1,
                    ),
                    else_=0,
                )
            ).label("no_answer_count"),
            func.sum(
                case(
                    (func.jsonb_array_length(ChatRecord.reference_docs) > 0, 1),
                    else_=0,
                )
            ).label("cited_count"),
        ),
        project_ids,
        date_from,
        date_to,
    )
    chat_row = session.execute(chat_aggregates).one()
    chat_count = int(chat_row.chat_count or 0)
    no_answer = int(chat_row.no_answer_count or 0)
    cited = int(chat_row.cited_count or 0)
    values = {
        "document_count": document_count,
        "active_documents": active_documents,
        "deleted_documents": deleted_documents,
        "chat_count": chat_count,
        "no_answer_rate": _rate(no_answer, chat_count),
        "cited_answer_rate": _rate(cited, chat_count),
        "validation_run_count": validation_total,
        "validation_pass_rate": _rate(validation_completed, validation_total),
    }
    return [{"metric_key": key, "metric_value": value, "date_from": _iso(date_from), "date_to": _iso(date_to)} for key, value in values.items()]


def _project_rankings(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int = 20) -> list[ReportProjectRankingItem]:
    projects = list(
        session.scalars(
            _project_report_statement(
                "project_ranking",
                project_ids,
                date_from,
                date_to,
            ).limit(limit)
        )
    )
    rows = _project_batch_rows(
        session,
        "project_ranking",
        projects,
        date_from,
        date_to,
        rank_offset=0,
    )
    citations = _grouped_values(
        session,
        ChatRecord.project_id,
        {row["project_id"] for row in rows},
        *_date_conditions(ChatRecord.created_at, date_from, date_to),
        value=func.coalesce(func.sum(func.jsonb_array_length(ChatRecord.reference_docs)), 0),
    )
    return [
        ReportProjectRankingItem(project_id=row["project_id"], project_name=row["project_name"], chat_count=row["qa_count"], validation_run_count=row["validation_runs"], citation_count=int(citations.get(row["project_id"], 0)))
        for row in rows
    ]


def _project_ranking_rows(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int) -> list[dict]:
    projects = _projects(session, project_ids)
    ids = {project.id for project in projects}
    pipeline_dates = _date_conditions(PipelineRun.created_at, date_from, date_to)
    pipeline_totals = _grouped_values(session, PipelineRun.project_id, ids, *pipeline_dates)
    pipeline_failures = _grouped_values(session, PipelineRun.project_id, ids, PipelineRun.status == "failed", *pipeline_dates)
    chat_counts = _grouped_values(session, ChatRecord.project_id, ids, *_date_conditions(ChatRecord.created_at, date_from, date_to))
    validation_counts = _grouped_values(session, ValidationRun.project_id, ids, *_date_conditions(ValidationRun.created_at, date_from, date_to))
    document_counts = _grouped_values(session, Document.project_id, ids, Document.is_deleted.is_(False))
    active_documents = _grouped_values(session, Document.project_id, ids, Document.status == "active", Document.is_deleted.is_(False))
    active_users = _grouped_values(session, ChatRecord.project_id, ids, value=func.count(func.distinct(ChatRecord.created_by)))
    rows: list[dict] = []
    for project in projects:
        pipeline_total = int(pipeline_totals.get(project.id, 0))
        pipeline_failed = int(pipeline_failures.get(project.id, 0))
        rows.append(
            {
                "project_id": project.id,
                "project_name": project.name,
                "document_count": int(document_counts.get(project.id, 0)),
                "active_documents": int(active_documents.get(project.id, 0)),
                "pipeline_runs": pipeline_total,
                "qa_count": int(chat_counts.get(project.id, 0)),
                "validation_runs": int(validation_counts.get(project.id, 0)),
                "active_users_30d": int(active_users.get(project.id, 0)),
                "success_rate": _rate(pipeline_total - pipeline_failed, pipeline_total),
                "failure_rate": _rate(pipeline_failed, pipeline_total),
            }
        )
    rows.sort(key=lambda item: (item["qa_count"], item["validation_runs"], item["pipeline_runs"]), reverse=True)
    return [dict({"rank": index + 1}, **row) for index, row in enumerate(rows[:limit])]


def _project_reference_rows(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int) -> list[dict]:
    references = _references(session, project_ids, date_from, date_to)
    grouped: dict[UUID, list[DocumentReference]] = {}
    for reference in references:
        grouped.setdefault(reference.source_project_id, []).append(reference)
    rows = []
    for source_project_id, items in grouped.items():
        scoped = {source_project_id}
        pending = _count_reference_events(session, scoped, date_from, date_to)
        rows.append(
            {
                "source_project_id": source_project_id,
                "source_project": items[0].source_project_name_snapshot,
                "reference_count": len(items),
                "target_project_count": len({item.target_project_id for item in items}),
                "referenced_document_count": len({item.source_document_id for item in items}),
                "new_references_30d": len(items),
                "pending_source_events": pending,
                "quality_score": max(0, 100 - pending * 5),
            }
        )
    rows.sort(key=lambda item: item["reference_count"], reverse=True)
    return [dict({"rank": index + 1}, **row) for index, row in enumerate(rows[:limit])]


def _document_reference_rows(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int) -> list[dict]:
    references = _references(session, project_ids, date_from, date_to)
    grouped: dict[UUID, list[DocumentReference]] = {}
    for reference in references:
        grouped.setdefault(reference.source_document_id, []).append(reference)
    rows = []
    for source_document_id, items in grouped.items():
        latest_version = session.get(DocumentVersion, items[0].source_version_id)
        rows.append(
            {
                "source_document_id": source_document_id,
                "document_name": items[0].source_document_name_snapshot,
                "source_project_id": items[0].source_project_id,
                "source_project": items[0].source_project_name_snapshot,
                "reference_count": len(items),
                "target_project_count": len({item.target_project_id for item in items}),
                "active_version": latest_version.version_label if latest_version else None,
                "last_source_update": _iso(latest_version.updated_at if latest_version else None),
                "pending_sync_count": _count_reference_events(session, {items[0].source_project_id}, date_from, date_to),
                "qa_hit_count": _count_chats(session, {items[0].source_project_id}, date_from, date_to),
                "human_correct_rate": _human_correct_rate(session, {items[0].source_project_id}, date_from, date_to),
            }
        )
    rows.sort(key=lambda item: item["reference_count"], reverse=True)
    return [dict({"rank": index + 1}, **row) for index, row in enumerate(rows[:limit])]


def _owner_project_rows(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int) -> list[dict]:
    projects = _projects(session, project_ids, limit)
    ids = {project.id for project in projects}
    if not ids:
        return []
    active_documents = _grouped_values(session, Document.project_id, ids, Document.status == "active", Document.is_deleted.is_(False))
    approvals: dict[tuple[UUID, str], int] = {
        (project_id, status): int(count)
        for project_id, status, count in session.execute(
            select(ApprovalRequest.project_id, ApprovalRequest.status, func.count())
            .where(ApprovalRequest.project_id.in_(ids), ApprovalRequest.status.in_(("pending_manager_review", "pending_owner_review", "approved")))
            .group_by(ApprovalRequest.project_id, ApprovalRequest.status)
        )
    }
    reference_dates = _date_conditions(DocumentReference.created_at, date_from, date_to)
    inbound = _grouped_values(session, DocumentReference.source_project_id, ids, DocumentReference.status == "active", *reference_dates)
    outbound = _grouped_values(session, DocumentReference.target_project_id, ids, DocumentReference.status == "active", *reference_dates)
    chat_dates = _date_conditions(ChatRecord.created_at, date_from, date_to)
    chats = _grouped_values(session, ChatRecord.project_id, ids, *chat_dates)
    no_answers = _grouped_values(session, ChatRecord.project_id, ids, *chat_dates,
        value=func.sum(case((ChatRecord.answer.like("無法確認%"), 1), else_=0)))
    validation_dates = _date_conditions(ValidationRun.created_at, date_from, date_to)
    validations = _grouped_values(session, ValidationRun.project_id, ids, *validation_dates)
    validations_completed = _grouped_values(session, ValidationRun.project_id, ids, ValidationRun.status == "completed", *validation_dates)
    open_alerts = _grouped_values(session, Notification.project_id, ids, Notification.resolved_at.is_(None))
    return [
        {
            "project_id": project.id,
            "project_name": project.name,
            "active_documents": int(active_documents.get(project.id, 0)),
            "pending_manager_review": approvals.get((project.id, "pending_manager_review"), 0),
            "pending_owner_review": approvals.get((project.id, "pending_owner_review"), 0),
            "approved_unpublished": approvals.get((project.id, "approved"), 0),
            "inbound_references": int(inbound.get(project.id, 0)),
            "outbound_references": int(outbound.get(project.id, 0)),
            "no_answer_rate": _rate(int(no_answers.get(project.id) or 0), int(chats.get(project.id, 0))),
            "validation_pass_rate": _rate(int(validations_completed.get(project.id, 0)), int(validations.get(project.id, 0))),
            "open_alerts": int(open_alerts.get(project.id, 0)),
        }
        for project in projects
    ]


def _pipeline_rows(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int) -> list[dict]:
    projects = _projects(session, project_ids, limit)
    ids = {project.id for project in projects}
    if not ids:
        return []
    duration_seconds = func.greatest(
        0.0,
        func.extract(
            "epoch",
            PipelineRun.completed_at
            - func.coalesce(PipelineRun.started_at, PipelineRun.created_at),
        ),
    )
    aggregate_query = _project_date_filters(
        select(
            PipelineRun.project_id,
            func.count(PipelineRun.id).label("pipeline_runs"),
            func.sum(
                case((PipelineRun.status == "completed", 1), else_=0)
            ).label("completed_runs"),
            func.sum(
                case((PipelineRun.status == "failed", 1), else_=0)
            ).label("failed_runs"),
            func.avg(duration_seconds)
            .filter(PipelineRun.completed_at.is_not(None))
            .label("avg_pipeline_seconds"),
            func.percentile_cont(0.95)
            .within_group(duration_seconds)
            .filter(PipelineRun.completed_at.is_not(None))
            .label("p95_pipeline_seconds"),
        ),
        PipelineRun,
        PipelineRun.created_at,
        ids,
        date_from,
        date_to,
    ).group_by(PipelineRun.project_id)
    aggregates = {row.project_id: row for row in session.execute(aggregate_query)}
    retry_query = _project_date_filters(
        select(PipelineRun.project_id, func.coalesce(func.sum(PipelineRunStep.retry_count), 0))
        .join(PipelineRun, PipelineRun.id == PipelineRunStep.run_id),
        PipelineRun,
        PipelineRun.created_at,
        ids,
        date_from,
        date_to,
    ).group_by(PipelineRun.project_id)
    retries = {project_id: int(total or 0) for project_id, total in session.execute(retry_query)}
    rows = []
    for project in projects:
        aggregate = aggregates.get(project.id)
        average = aggregate.avg_pipeline_seconds if aggregate is not None else None
        p95 = aggregate.p95_pipeline_seconds if aggregate is not None else None
        rows.append(
            {
                "project_id": project.id,
                "project_name": project.name,
                "pipeline_runs": int(aggregate.pipeline_runs or 0) if aggregate is not None else 0,
                "completed_runs": int(aggregate.completed_runs or 0) if aggregate is not None else 0,
                "failed_runs": int(aggregate.failed_runs or 0) if aggregate is not None else 0,
                "retry_count": retries.get(project.id, 0),
                "avg_pipeline_seconds": round(float(average), 2) if average is not None else None,
                "p95_pipeline_seconds": round(float(p95), 2) if p95 is not None else None,
            }
        )
    return rows


def _rag_quality_rows(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int) -> list[dict]:
    projects = _projects(session, project_ids, limit)
    ids = {project.id for project in projects}
    if not ids:
        return []
    aggregate_query = _chat_filters(
        select(
            ChatRecord.project_id,
            func.count(ChatRecord.id).label("qa_count"),
            func.sum(
                case((ChatRecord.answer.like("無法確認%"), 1), else_=0)
            ).label("no_answer_count"),
            func.sum(
                case(
                    (func.jsonb_array_length(ChatRecord.reference_docs) > 0, 1),
                    else_=0,
                )
            ).label("cited_count"),
            func.sum(
                case((ChatRecord.evaluation == "correct", 1), else_=0)
            ).label("correct_count"),
            func.sum(
                case(
                    (ChatRecord.evaluation == "needs_revision", 1),
                    else_=0,
                )
            ).label("needs_revision_count"),
            func.sum(
                case(
                    (ChatRecord.evaluation != "not_evaluated", 1),
                    else_=0,
                )
            ).label("evaluated_count"),
        ),
        ids,
        date_from,
        date_to,
    ).group_by(ChatRecord.project_id)
    aggregates = {row.project_id: row for row in session.execute(aggregate_query)}
    rows = []
    for project in projects:
        aggregate = aggregates.get(project.id)
        if aggregate is None:
            rows.append({"project_id": project.id, "project_name": project.name, "qa_count": 0, "no_answer_rate": 0.0,
                "cited_answer_rate": 0.0, "human_correct_rate": 0.0, "needs_revision_rate": 0.0})
            continue
        qa_count = int(aggregate.qa_count or 0)
        evaluated_count = int(aggregate.evaluated_count or 0)
        rows.append(
            {
                "project_id": project.id,
                "project_name": project.name,
                "qa_count": qa_count,
                "no_answer_rate": _rate(
                    int(aggregate.no_answer_count or 0),
                    qa_count,
                ),
                "cited_answer_rate": _rate(
                    int(aggregate.cited_count or 0),
                    qa_count,
                ),
                "human_correct_rate": _rate(
                    int(aggregate.correct_count or 0),
                    evaluated_count,
                ),
                "needs_revision_rate": _rate(
                    int(aggregate.needs_revision_count or 0),
                    evaluated_count,
                ),
            }
        )
    return rows


def _validation_rows(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int) -> list[dict]:
    rows = []
    for project in _projects(session, project_ids, limit):
        scoped = {project.id}
        run_query = _project_date_filters(
            select(
                func.count(ValidationRun.id).label("validation_runs"),
                func.sum(
                    case((ValidationRun.status == "completed", 1), else_=0)
                ).label("completed_runs"),
                func.sum(
                    case(
                        (
                            ValidationRun.status.in_(("failed", "partial_failed")),
                            1,
                        ),
                        else_=0,
                    )
                ).label("failed_runs"),
            ),
            ValidationRun,
            ValidationRun.created_at,
            scoped,
            date_from,
            date_to,
        )
        run_aggregate = session.execute(run_query).one()
        item_query = (
            select(
                func.sum(
                    case(
                        (
                            (ValidationRunItem.score.is_not(None))
                            & (ValidationRunItem.score >= Decimal("0.8")),
                            1,
                        ),
                        else_=0,
                    )
                ).label("passed_items"),
                func.sum(
                    case(
                        (ValidationRunItem.score.is_not(None), 1),
                        else_=0,
                    )
                ).label("scored_items"),
                func.sum(
                    case((ValidationRunItem.status == "failed", 1), else_=0)
                ).label("failed_questions"),
                func.sum(
                    case(
                        (
                            (ValidationRunItem.score.is_not(None))
                            & (ValidationRunItem.score < Decimal("0.8")),
                            1,
                        ),
                        else_=0,
                    )
                ).label("manual_review_count"),
            )
            .join(
                ValidationRun,
                ValidationRun.id == ValidationRunItem.run_id,
            )
            .where(ValidationRunItem.is_current.is_(True))
        )
        item_query = _project_date_filters(
            item_query,
            ValidationRun,
            ValidationRun.created_at,
            scoped,
            date_from,
            date_to,
        )
        item_aggregate = session.execute(item_query).one()
        rows.append(
            {
                "project_id": project.id,
                "project_name": project.name,
                "validation_runs": int(run_aggregate.validation_runs or 0),
                "completed_runs": int(run_aggregate.completed_runs or 0),
                "failed_runs": int(run_aggregate.failed_runs or 0),
                "pass_rate": _rate(
                    int(item_aggregate.passed_items or 0),
                    int(item_aggregate.scored_items or 0),
                ),
                "failed_questions": int(item_aggregate.failed_questions or 0),
                "manual_review_count": int(
                    item_aggregate.manual_review_count or 0
                ),
            }
        )
    return rows


def _model_usage_rows(
    session: Session,
    project_ids: set[UUID] | None,
    date_from: datetime | None,
    date_to: datetime | None,
    limit: int,
    *,
    model_type: str | None = None,
    usage_purpose: str | None = None,
    source_channel: str | None = None,
    usage_status: str | None = None,
    offset: int = 0,
) -> list[dict]:
    statement = _model_usage_statement(
        project_ids,
        date_from,
        date_to,
        model_type=model_type,
        usage_purpose=usage_purpose,
        source_channel=source_channel,
        usage_status=usage_status,
    )
    return [
        _model_usage_mapping(row)
        for row in session.execute(statement.offset(offset).limit(limit))
    ]


def _model_usage_statement(
    project_ids: set[UUID] | None,
    date_from: datetime | None,
    date_to: datetime | None,
    *,
    model_type: str | None = None,
    usage_purpose: str | None = None,
    source_channel: str | None = None,
    usage_status: str | None = None,
):
    effective_model_name = func.coalesce(
        AIModel.config["model_name"].astext,
        AIModel.name,
    )
    attempted = func.sum(
        case((AIModelUsageEvent.attempted.is_(True), 1), else_=0)
    ).label("call_count")
    successes = func.sum(
        case(
            (
                and_(
                    AIModelUsageEvent.attempted.is_(True),
                    AIModelUsageEvent.status == "success",
                ),
                1,
            ),
            else_=0,
        )
    ).label("success_count")
    failures = func.sum(
        case(
            (
                and_(
                    AIModelUsageEvent.attempted.is_(True),
                    AIModelUsageEvent.status.in_(
                        ("failed", "timeout", "cancelled", "partial")
                    ),
                ),
                1,
            ),
            else_=0,
        )
    ).label("failure_count")
    native_pdf = and_(AIModelUsageEvent.model_type == "OCR", AIModelUsageEvent.attempted.is_(True),
                      func.coalesce(AIModelUsageEvent.metadata_["input_mode"].astext, "") == "native_pdf")
    ocr_attempt = and_(AIModelUsageEvent.model_type == "OCR", AIModelUsageEvent.attempted.is_(True))
    legacy_image = and_(ocr_attempt, ~native_pdf)
    statement = (
        select(
            AIModelUsageEvent.model_type.label("model_type"),
            AIModel.name.label("ai_model_name"),
            func.min(effective_model_name).label("model_name"),
            AIModelUsageEvent.provider.label("provider"),
            Project.name.label("project_name"),
            AIModelUsageEvent.usage_purpose.label("usage_purpose"),
            AIModelUsageEvent.source_channel.label("source_channel"),
            AIModelUsageEvent.cost_currency.label("currency"),
            func.sum(case((and_(AIModelUsageEvent.attempted.is_(True), AIModelUsageEvent.total_tokens.is_not(None)), 1), else_=0)).label("known_token_calls"),
            func.sum(case((and_(AIModelUsageEvent.attempted.is_(True), AIModelUsageEvent.total_tokens.is_(None)), 1), else_=0)).label("unknown_token_calls"),
            func.count(func.distinct(case((native_pdf, func.coalesce(AIModelUsageEvent.document_version_id,
                OCRDocumentReceipt.original_document_version_id)), else_=None))).label("native_pdf_documents"),
            func.sum(case((and_(ocr_attempt, AIModelUsageEvent.ocr_pages.is_not(None)), 1), else_=0)).label("known_page_calls"),
            func.sum(case((and_(ocr_attempt, AIModelUsageEvent.ocr_pages.is_(None)), 1), else_=0)).label("unknown_page_calls"),
            func.sum(case((and_(legacy_image, AIModelUsageEvent.ocr_images.is_not(None)), 1), else_=0)).label("known_image_calls"),
            func.sum(case((and_(legacy_image, AIModelUsageEvent.ocr_images.is_(None)), 1), else_=0)).label("unknown_image_calls"),
            attempted,
            successes,
            failures,
            func.coalesce(func.sum(AIModelUsageEvent.input_tokens), 0).label(
                "input_tokens"
            ),
            func.coalesce(func.sum(AIModelUsageEvent.output_tokens), 0).label(
                "output_tokens"
            ),
            func.coalesce(func.sum(AIModelUsageEvent.total_tokens), 0).label(
                "total_tokens"
            ),
            func.coalesce(func.sum(AIModelUsageEvent.embedding_tokens), 0).label(
                "embedding_tokens"
            ),
            func.coalesce(func.sum(AIModelUsageEvent.ocr_pages), 0).label(
                "ocr_pages"
            ),
            func.coalesce(func.sum(AIModelUsageEvent.ocr_images), 0).label(
                "ocr_images"
            ),
            func.coalesce(func.sum(AIModelUsageEvent.vector_count), 0).label(
                "vector_count"
            ),
            func.coalesce(func.sum(AIModelUsageEvent.chunk_count), 0).label(
                "chunk_count"
            ),
            func.avg(AIModelUsageEvent.latency_ms).label("avg_latency_ms"),
            func.percentile_cont(0.95)
            .within_group(AIModelUsageEvent.latency_ms)
            .label("p95_latency_ms"),
            func.sum(AIModelUsageEvent.provider_reported_cost).label(
                "provider_reported_cost"
            ),
            func.sum(AIModelUsageEvent.estimated_cost).label("estimated_cost"),
            func.min(AIModelUsageEvent.cost_source).label("min_cost_source"),
            func.max(AIModelUsageEvent.cost_source).label("max_cost_source"),
        )
        .join(AIModel, AIModel.id == AIModelUsageEvent.model_id)
        .outerjoin(OCRDocumentReceipt, OCRDocumentReceipt.usage_event_id == AIModelUsageEvent.id)
        .outerjoin(Project, Project.id == AIModelUsageEvent.project_id)
    )
    if project_ids is not None:
        statement = statement.where(AIModelUsageEvent.project_id.in_(project_ids))
    if date_from is not None:
        statement = statement.where(AIModelUsageEvent.created_at >= date_from)
    if date_to is not None:
        statement = statement.where(AIModelUsageEvent.created_at <= date_to)
    if model_type:
        statement = statement.where(AIModelUsageEvent.model_type == model_type)
    if usage_purpose:
        statement = statement.where(AIModelUsageEvent.usage_purpose == usage_purpose)
    if source_channel:
        statement = statement.where(AIModelUsageEvent.source_channel == source_channel)
    if usage_status:
        statement = statement.where(AIModelUsageEvent.status == usage_status)
    group_columns = (
        AIModelUsageEvent.model_type,
        AIModel.name,
        AIModelUsageEvent.provider,
        Project.name,
        AIModelUsageEvent.usage_purpose,
        AIModelUsageEvent.source_channel,
        AIModelUsageEvent.cost_currency,
    )
    return statement.group_by(*group_columns).order_by(
        AIModelUsageEvent.model_type,
        AIModel.name,
        AIModelUsageEvent.provider,
        Project.name.nulls_first(),
        AIModelUsageEvent.usage_purpose,
        AIModelUsageEvent.source_channel,
        AIModelUsageEvent.cost_currency.nulls_first(),
    )


def _count_status(known, unknown) -> str:
    if unknown:
        return "partial" if known else "unknown"
    return "known" if known else "not_applicable"


def _model_usage_mapping(row) -> dict:
    mapping = row._mapping
    calls = int(mapping["call_count"] or 0)
    failures = int(mapping["failure_count"] or 0)
    cost_source = (
        mapping["min_cost_source"]
        if mapping["min_cost_source"] == mapping["max_cost_source"]
        else "mixed"
    )
    return {
        "model_type": mapping["model_type"],
        "ai_model_name": mapping["ai_model_name"],
        "provider": mapping["provider"],
        "model_name": mapping["model_name"],
        "project_name": mapping["project_name"],
        "usage_purpose": mapping["usage_purpose"],
        "source_channel": mapping["source_channel"],
        "call_count": calls,
        "success_count": int(mapping["success_count"] or 0),
        "failure_count": failures,
        "input_tokens": int(mapping["input_tokens"] or 0),
        "output_tokens": int(mapping["output_tokens"] or 0),
        "total_tokens": int(mapping["total_tokens"] or 0),
        "embedding_tokens": int(mapping["embedding_tokens"] or 0),
        "token_count_status": _count_status(mapping["known_token_calls"], mapping["unknown_token_calls"]),
        "native_pdf_documents": int(mapping["native_pdf_documents"] or 0),
        "page_count_status": _count_status(mapping["known_page_calls"], mapping["unknown_page_calls"]),
        "image_count_status": _count_status(mapping["known_image_calls"], mapping["unknown_image_calls"]),
        "ocr_pages": int(mapping["ocr_pages"] or 0),
        "ocr_images": int(mapping["ocr_images"] or 0),
        "vector_count": int(mapping["vector_count"] or 0),
        "chunk_count": int(mapping["chunk_count"] or 0),
        "avg_latency_ms": round(float(mapping["avg_latency_ms"]), 2)
        if mapping["avg_latency_ms"] is not None
        else None,
        "p95_latency_ms": float(mapping["p95_latency_ms"])
        if mapping["p95_latency_ms"] is not None
        else None,
        "provider_reported_cost": float(mapping["provider_reported_cost"])
        if mapping["provider_reported_cost"] is not None
        and cost_source in {"provider_reported", "mixed"}
        else None,
        "estimated_cost": float(mapping["estimated_cost"])
        if mapping["estimated_cost"] is not None
        and cost_source in {"estimated", "mixed"}
        else None,
        "currency": mapping["currency"],
        "cost_source": cost_source,
        "error_rate": round(failures / calls, 5) if calls else 0,
    }


def _alert_rows(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None, limit: int) -> list[dict]:
    notifications = list(session.scalars(_project_date_filters(select(Notification), Notification, Notification.created_at, project_ids, date_from, date_to)))
    grouped: dict[tuple[str, UUID | None], list[Notification]] = {}
    for notification in notifications:
        if notification.resolved_at is None:
            grouped.setdefault((notification.notification_type, notification.project_id), []).append(notification)
    rows = []
    project_names = {project.id: project.name for project in _projects(session, project_ids)}
    for (alert_type, pid), items in grouped.items():
        rows.append({"level": _alert_level(items), "alert_type": alert_type, "project_id": pid, "project_name": project_names.get(pid, "全系統" if pid is None else ""), "count": len(items), "oldest_at": _iso(min(item.created_at for item in items))})
    rows.sort(key=lambda item: item["count"], reverse=True)
    return rows[:limit]


def _references(session: Session, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None) -> list[DocumentReference]:
    query = select(DocumentReference).where(DocumentReference.status == "active")
    if project_ids is not None:
        query = query.where((DocumentReference.source_project_id.in_(project_ids)) | (DocumentReference.target_project_id.in_(project_ids)))
    if date_from:
        query = query.where(DocumentReference.created_at >= date_from)
    if date_to:
        query = query.where(DocumentReference.created_at <= date_to)
    return list(session.scalars(query))


def _project_date_filters(query, model, date_column, project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None):
    if project_ids is not None and hasattr(model, "project_id"):
        query = query.where(model.project_id.in_(project_ids))
    if date_from:
        query = query.where(date_column >= date_from)
    if date_to:
        query = query.where(date_column <= date_to)
    return query


def _grouped_reference_events(session: Session, project_ids: set[UUID], date_from: datetime | None, date_to: datetime | None) -> dict:
    """Unresolved reference events per source project (the per-project form of `_count_reference_events`)."""
    return _grouped_values(session, DocumentReferenceEvent.source_project_id, project_ids, DocumentReferenceEvent.resolved_at.is_(None),
                           *_date_conditions(DocumentReferenceEvent.created_at, date_from, date_to))


def _grouped_human_correct_rates(session: Session, project_ids: set[UUID], date_from: datetime | None, date_to: datetime | None) -> dict:
    """The per-project form of `_human_correct_rate`, one GROUP BY query."""
    if not project_ids:
        return {}
    statement = select(
        ChatRecord.project_id,
        func.sum(case((ChatRecord.evaluation != "not_evaluated", 1), else_=0)),
        func.sum(case((ChatRecord.evaluation == "correct", 1), else_=0)),
    ).where(ChatRecord.project_id.in_(project_ids), *_date_conditions(ChatRecord.created_at, date_from, date_to)).group_by(ChatRecord.project_id)
    return {project_id: _rate(int(correct or 0), int(evaluated or 0)) for project_id, evaluated, correct in session.execute(statement)}


def _count_reference_events(session: Session, project_ids: set[UUID], date_from: datetime | None, date_to: datetime | None) -> int:
    query = select(func.count()).select_from(DocumentReferenceEvent).where(DocumentReferenceEvent.source_project_id.in_(project_ids), DocumentReferenceEvent.resolved_at.is_(None))
    if date_from:
        query = query.where(DocumentReferenceEvent.created_at >= date_from)
    if date_to:
        query = query.where(DocumentReferenceEvent.created_at <= date_to)
    return int(session.scalar(query) or 0)


def _human_correct_rate(session: Session, project_ids: set[UUID], date_from: datetime | None, date_to: datetime | None) -> float:
    query = _chat_filters(
        select(
            func.sum(
                case(
                    (ChatRecord.evaluation != "not_evaluated", 1),
                    else_=0,
                )
            ).label("evaluated"),
            func.sum(
                case((ChatRecord.evaluation == "correct", 1), else_=0)
            ).label("correct"),
        ),
        project_ids,
        date_from,
        date_to,
    )
    row = session.execute(query).one()
    return _rate(int(row.correct or 0), int(row.evaluated or 0))


def _alert_level(items: list[Notification]) -> str:
    if any(item.severity in {"critical", "high"} for item in items):
        return "high"
    if any(item.severity == "medium" for item in items):
        return "medium"
    return "low"


def _rate(numerator: int | float, denominator: int | float) -> float:
    return round(float(numerator) / float(denominator), 6) if denominator else 0.0


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _localized_headers(locale: str, columns: list[str]) -> list[str]:
    labels = HEADER_LABELS["en" if locale.lower().startswith("en") else "zh"]
    return [labels.get(column, column) for column in columns]


def _report_count_value(row: dict, key: str, locale: str):
    status_key = {"ocr_pages": "page_count_status", "ocr_images": "image_count_status"}.get(key)
    if key in {"input_tokens", "output_tokens", "total_tokens", "embedding_tokens"}:
        status_key = "token_count_status"
    if status_key is None:
        return row.get(key)
    english = locale.lower().startswith("en")
    labels = ("Unknown", "Not applicable", "partly unknown") if english else ("未知", "不適用", "部分未知")
    status = row.get(status_key)
    if status == "unknown":
        return labels[0]
    if status == "not_applicable":
        return labels[1]
    if status == "partial":
        return f"{row.get(key, '')} ({labels[2]})"
    return row.get(key)


def _csv_value(value) -> str | int | float:
    if value is None:
        return ""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bool):
        return int(value)
    return value


def _report_csv_row(values: list) -> str:
    return csv_row(values)


def _report_filename(topic: str, date_from: datetime | None, date_to: datetime | None) -> str:
    start = date_from.date().isoformat() if date_from else "all"
    end = date_to.date().isoformat() if date_to else "all"
    return f"nomosmart_{topic}_{start}_{end}.csv"
