"use client";

import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { Modal } from "@/components/Modal";
import { CheckCircle2, Clock3, FolderSync, Layers3, ListRestart, RotateCcw, UploadCloud, X } from "lucide-react";
import { StatusBadge } from "@/components/AppShell";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import type { CreatedKnowledgeDocument } from "@/components/KnowledgeSourceModals";
import { ReferenceVersionSelect } from "@/components/ReferenceVersionSelect";
import { getDocumentLifecycleImpact, getImpactedProjects, getPipelineDetail, listDataSourceSyncRuns, listProjectReferenceSources, switchActiveDocumentVersion, updateDocumentReferenceVersion, updateProjectDocumentFile, type DataSyncRunResponse, type DocumentSummary, type ReferenceSourceVersionResponse } from "@/lib/api";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { useReadResource } from "@/lib/useReadResource";
import type { useDocumentList } from "@/lib/useDocumentList";
import { displayDateTime, FILE_UPLOAD_SOURCE, formatSyncDate, getReferenceSource, getSourceState, isServiceDocument, isWorkingVersion, liveDocumentFromSummary, nextVersionLabel, normalizeVersion, serviceTypeLabel, sourceTypeLabel, syncRunLabel, syncRunStep, versionBlocksUpdate, type DocumentItem, type VersionSwitchTarget } from "./importDocumentModel";
import { AffectedProjects } from "./AffectedProjects";
import type { ImportPageDeps } from "./pageDeps";

type DocumentList = ReturnType<typeof useDocumentList>;
type ProjectVersionStateDeps = Pick<ImportPageDeps, "apiFetch" | "format" | "params" | "t"> & {
  allDocuments: DocumentList["allDocuments"];
  syncRunsByDataSource: Record<string, DataSyncRunResponse[]>;
  setSyncRunsByDataSource: Dispatch<SetStateAction<Record<string, DataSyncRunResponse[]>>>;
  setSyncRunLoading: Dispatch<SetStateAction<Record<string, boolean>>>;
};
/** Page dependencies shared with the document version actions. */
type ProjectVersionDeps = Pick<ImportPageDeps, "apiFetch" | "format" | "params" | "t"> & Pick<DocumentList, "setCreatedImports" | "setLiveDocuments"> & {
  refreshDocuments: (ids: string[]) => Promise<unknown>;
  projectReady: boolean;
  canEditLifecycle: boolean;
  canUpdateSource: boolean;
  canUpdateReference: boolean;
};
type ProjectVersionViewDeps = Pick<ImportPageDeps, "format" | "locale" | "t"> & {
  canEditLifecycle: boolean;
  /** The project's `can_update_source` and `can_create_reference`; without them the update controls are not shown. */
  canUpdateSource: boolean;
  canUpdateReference: boolean;
  /** CHG-538 UIFIX538-001: the project's `can_sync_source`; false shows the sync action unavailable. */
  canSyncSource?: boolean;
  localize: (message: string) => string;
  syncRunLoading: Record<string, boolean>;
  refreshDataSourceSyncRuns: (dataSourceId: string) => Promise<DataSyncRunResponse[]>;
  syncNow: (document: DocumentItem, signal?: AbortSignal) => Promise<void>;
};

type ProjectVersionState = ReturnType<typeof useProjectVersionState>;

/** Reads one data source's sync runs into the shared per-source map and loading flags (OPT424-035). */
function useDataSourceSyncRunsRead(
  apiFetch: ProjectVersionStateDeps["apiFetch"],
  projectId: string,
  dataSourceId: string | null,
  setSyncRunsByDataSource: ProjectVersionStateDeps["setSyncRunsByDataSource"],
  setSyncRunLoading: ProjectVersionStateDeps["setSyncRunLoading"],
) {
  const readSyncRuns = useCallback((signal: AbortSignal) => dataSourceId ? listDataSourceSyncRuns(apiFetch, projectId, dataSourceId, signal) : Promise.resolve([]), [apiFetch, projectId, dataSourceId]);
  useReadResource<DataSyncRunResponse[]>(readSyncRuns, dataSourceId, Boolean(dataSourceId), {
    onStart: () => { if (dataSourceId) setSyncRunLoading((current) => ({ ...current, [dataSourceId]: true })); },
    onData: (runs) => {
      if (!dataSourceId) return;
      setSyncRunsByDataSource((current) => ({ ...current, [dataSourceId]: runs }));
      setSyncRunLoading((current) => ({ ...current, [dataSourceId]: false }));
    },
    onError: () => {
      if (!dataSourceId) return;
      setSyncRunsByDataSource((current) => ({ ...current, [dataSourceId]: [] }));
      setSyncRunLoading((current) => ({ ...current, [dataSourceId]: false }));
    },
  });
}

/** Document version, reference update and active-version switch state (split from the project import page, OPT424-038). */
export function useProjectVersionState(deps: ProjectVersionStateDeps) {
  const { apiFetch, format, params, t, allDocuments, syncRunsByDataSource, setSyncRunsByDataSource, setSyncRunLoading } = deps;
  const [versionDocumentId, openVersionDocument] = useState<string | null>(null);
  const updateFileInputRef = useRef<HTMLInputElement>(null);
  const updateFileButtonRef = useRef<HTMLButtonElement>(null);
  // DOC-005: the chosen file waits here until the user confirms the new version.
  const [updateFile, setUpdateFile] = useState<File | null>(null);
  // CHG-538 UIFIX538-002: a sync started in the version window is followed only while that window stays open.
  const syncPolling = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    syncPolling.current = controller;
    return () => controller.abort();
  }, [versionDocumentId]);
  const [versionUpdateBusy, setVersionUpdateBusy] = useState(false);
  const [versionUpdateError, setVersionUpdateError] = useState("");
  const [versionUpdateNotice, setVersionUpdateNotice] = useState("");
  // A chosen file and its messages belong to one opening of the window.
  const setVersionDocumentId = useCallback((documentId: string | null) => {
    openVersionDocument(documentId);
    setUpdateFile(null);
    setVersionUpdateError("");
    setVersionUpdateNotice("");
  }, []);
  const [versionSwitchTarget, setVersionSwitchTarget] = useState<VersionSwitchTarget | null>(null);
  const [versionSwitchReason, setVersionSwitchReason] = useState("");
  const [versionSwitchBusy, setVersionSwitchBusy] = useState(false);
  const [versionSwitchError, setVersionSwitchError] = useState("");
  const [referenceUpdateVersions, setReferenceUpdateVersions] = useState<ReferenceSourceVersionResponse[]>([]);
  const [referenceUpdateVersionId, setReferenceUpdateVersionId] = useState("");
  const [referenceUpdateOldConfirmed, setReferenceUpdateOldConfirmed] = useState(false);
  const versionDocument = allDocuments.find((document) => document.id === versionDocumentId);
  const versionReferenceSource = versionDocument ? getReferenceSource(versionDocument) : null;
  const displayedVersions = versionDocument ? versionDocument.versions : [];
  const versionDataSourceId = versionDocument && "dataSourceId" in versionDocument ? versionDocument.dataSourceId : undefined;
  const currentSyncRuns = versionDataSourceId ? syncRunsByDataSource[versionDataSourceId] ?? [] : [];

  // OPT424-035: sync runs of the open data source are a read resource feeding the shared per-source map.
  const projectId = params.id;
  useDataSourceSyncRunsRead(apiFetch, projectId, versionDataSourceId ?? null, setSyncRunsByDataSource, setSyncRunLoading);

  useEffect(() => {
    // Opening another document resets the reference update form before loading its versions.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setVersionUpdateError("");
    setVersionUpdateNotice("");
    setReferenceUpdateVersions([]);
    setReferenceUpdateVersionId("");
    setReferenceUpdateOldConfirmed(false);
  }, [versionReferenceSource]);

  // OPT424-035: the source versions offered for a reference update are a read resource.
  const referenceKey = versionReferenceSource?.referenceId && versionReferenceSource.sourceDocumentId && versionReferenceSource.hasAccess
    ? JSON.stringify([versionReferenceSource.referenceId, versionReferenceSource.sourceDocumentId, versionReferenceSource.sourceVersionId]) : null;
  const readReferenceSources = useCallback((signal: AbortSignal) => listProjectReferenceSources(apiFetch, projectId, signal), [apiFetch, projectId]);
  const referenceSourcesRead = useReadResource(readReferenceSources, referenceKey, referenceKey !== null, {
    onData: (projects) => {
      const source = versionReferenceSource;
      const documents = projects.flatMap((project) => project.documents);
      const sourceDocument = documents.find((document) => document.id === source?.sourceDocumentId);
      const versions = sourceDocument?.versions ?? [];
      setReferenceUpdateVersions(versions);
      const selected = versions.find((version) => version.id === source?.sourceVersionId) ?? versions.find((version) => version.status === "active") ?? versions[0];
      setReferenceUpdateVersionId(selected?.id ?? "");
    },
    onError: (error) => setVersionUpdateError(operationalErrorMessage(error, t, format, "referenceLoadSourcesFailed")),
  });
  const referenceUpdateLoading = referenceKey !== null && referenceSourcesRead.status === "loading";
  return { syncPolling, versionDocumentId, setVersionDocumentId, updateFileInputRef, updateFileButtonRef, updateFile, setUpdateFile, versionUpdateBusy, setVersionUpdateBusy, versionUpdateError, setVersionUpdateError, versionUpdateNotice, setVersionUpdateNotice, versionSwitchTarget, setVersionSwitchTarget, versionSwitchReason, setVersionSwitchReason, versionSwitchBusy, setVersionSwitchBusy, versionSwitchError, setVersionSwitchError, referenceUpdateVersions, setReferenceUpdateVersions, referenceUpdateVersionId, setReferenceUpdateVersionId, referenceUpdateOldConfirmed, setReferenceUpdateOldConfirmed, referenceUpdateLoading, versionDocument, versionReferenceSource, displayedVersions, versionDataSourceId, currentSyncRuns };
}

/** Document version actions, created each render once page dependencies exist. */
export function createProjectVersionActions(state: ProjectVersionState, deps: ProjectVersionDeps) {
  const { apiFetch, format, params, t, projectReady, canEditLifecycle, canUpdateSource, canUpdateReference, refreshDocuments, setCreatedImports, setLiveDocuments } = deps;
  const { setVersionDocumentId, updateFileButtonRef, updateFile, setUpdateFile, versionUpdateBusy, setVersionUpdateBusy, setVersionUpdateError, setVersionUpdateNotice, versionSwitchTarget, setVersionSwitchTarget, versionSwitchReason, setVersionSwitchReason, versionSwitchBusy, setVersionSwitchBusy, setVersionSwitchError, referenceUpdateVersions, referenceUpdateVersionId, referenceUpdateOldConfirmed, setReferenceUpdateOldConfirmed, versionDocument, versionReferenceSource } = state;

  async function hydrateUpdatedDocument(document: DocumentSummary) {
    const versionId = document.latest_version?.id;
    const pipelineId = document.latest_pipeline?.id;
    if (!versionId || !pipelineId) return liveDocumentFromSummary(document, t);
    try {
      const detail = await getPipelineDetail(apiFetch, params.id, document.id, versionId, pipelineId);
      return liveDocumentFromSummary(document, t, detail);
    } catch {
      return liveDocumentFromSummary(document, t);
    }
  }

  async function applyUpdatedDocument(document: DocumentSummary) {
    const next = await hydrateUpdatedDocument(document);
    setLiveDocuments((current) => current.map((item) => item.id === next.id ? next : item));
    setCreatedImports((current) => current.map((item) => item.id === next.id ? next : item));
    return next;
  }

  function chooseUpdateFile(file: File | null | undefined) {
    if (!file || versionUpdateBusy) return;
    setUpdateFile(file);
    setVersionUpdateError("");
    setVersionUpdateNotice("");
  }

  function cancelFileUpdate() {
    setUpdateFile(null);
    updateFileButtonRef.current?.focus();
  }

  async function updateCurrentFileVersion() {
    const file = updateFile;
    if (!projectReady || !canUpdateSource || !file || !versionDocument?.isLive || versionUpdateBusy) return;
    setVersionUpdateBusy(true);
    setVersionUpdateError("");
    setVersionUpdateNotice("");
    try {
      const response = await updateProjectDocumentFile(apiFetch, params.id, versionDocument.id, file);
      if (response.no_change) {
        setUpdateFile(null);
        setVersionUpdateNotice(t("projectImportUpdateNoChange"));
        return;
      }
      const next = await applyUpdatedDocument(response.document);
      setVersionDocumentId(next.id);
      setVersionUpdateNotice(t("projectImportUpdateStarted"));
    } catch (error) {
      setVersionUpdateError(operationalErrorMessage(error, t, format, "projectImportUpdateFailed"));
    } finally {
      setVersionUpdateBusy(false);
    }
  }

  async function updateCurrentReferenceVersion() {
    const source = versionReferenceSource;
    if (!projectReady || !canUpdateReference || !source?.referenceId || !referenceUpdateVersionId || versionUpdateBusy) return;
    const selected = referenceUpdateVersions.find((version) => version.id === referenceUpdateVersionId);
    if (selected && selected.status !== "active" && !referenceUpdateOldConfirmed) {
      setVersionUpdateError(t("projectImportReferenceOldVersionConfirmRequired"));
      return;
    }
    setVersionUpdateBusy(true);
    setVersionUpdateError("");
    setVersionUpdateNotice("");
    try {
      const response = await updateDocumentReferenceVersion(apiFetch, source.referenceId, { source_version_id: referenceUpdateVersionId, old_version_confirmed: referenceUpdateOldConfirmed });
      const next = await applyUpdatedDocument(response.document);
      setVersionDocumentId(next.id);
      setVersionUpdateNotice(response.no_change ? t("projectImportReferenceNoChange") : t("projectImportReferenceUpdateStarted"));
      setReferenceUpdateOldConfirmed(false);
    } catch (error) {
      setVersionUpdateError(operationalErrorMessage(error, t, format, "projectImportUpdateFailed"));
    } finally {
      setVersionUpdateBusy(false);
    }
  }

  function requestVersionSwitch(version: CreatedKnowledgeDocument["versions"][number]) {
    if (!versionDocument || version.status !== "inactive" || !canEditLifecycle) return;
    setVersionSwitchTarget({ document: versionDocument, version });
    setVersionSwitchReason(format("projectImportSwitchActiveDefaultReason", { version: version.label }));
    setVersionSwitchError("");
    // The list holds only the projects this person can see; the impact counts every reference, as for a deletion.
    getDocumentLifecycleImpact(apiFetch, params.id, versionDocument.id, "inactive").then((impact) => getImpactedProjects(apiFetch, versionDocument.id, impact.impacted_reference_count)).then(
      (affected) => setVersionSwitchTarget((current) => current?.version.id === version.id ? { ...current, affected } : current),
      (error) => setVersionSwitchError(operationalErrorMessage(error, t, format, "projectImportImpactLoadFailed")));
  }

  async function confirmVersionSwitch() {
    if (!canEditLifecycle || !versionSwitchTarget?.affected || versionSwitchBusy) return;
    const target = versionSwitchTarget;
    const reason = versionSwitchReason.trim();
    if (!reason) {
      setVersionSwitchError(t("projectImportSwitchActiveReasonRequired"));
      return;
    }
    if (!target.version.lockVersion) {
      setVersionSwitchError(t("projectImportMissingLockVersion"));
      return;
    }
    setVersionSwitchBusy(true);
    setVersionSwitchError("");
    setVersionUpdateError("");
    setVersionUpdateNotice("");
    try {
      await switchActiveDocumentVersion(apiFetch, target.version.id, {
        lock_version: target.version.lockVersion,
        impact_confirmed: true,
        audit_reason: reason
      });
      await refreshDocuments([target.document.id]);
      setVersionDocumentId(target.document.id);
      setVersionSwitchTarget(null);
      setVersionSwitchReason("");
      setVersionUpdateNotice(format("projectImportVersionSwitchSuccess", { version: target.version.label }));
    } catch (error) {
      setVersionSwitchError(operationalErrorMessage(error, t, format, "projectImportVersionSwitchFailed"));
    } finally {
      setVersionSwitchBusy(false);
    }
  }

  return { chooseUpdateFile, cancelFileUpdate, updateCurrentFileVersion, updateCurrentReferenceVersion, requestVersionSwitch, confirmVersionSwitch };
}

type ProjectVersionActions = ReturnType<typeof createProjectVersionActions>;

/** Document version dialogs: JSX moved verbatim from the project import page (OPT424-038). */
export function createProjectVersionView(state: ProjectVersionState, actions: ProjectVersionActions, deps: ProjectVersionViewDeps) {
  const { syncPolling, setVersionDocumentId, updateFileInputRef, updateFileButtonRef, updateFile, versionUpdateBusy, versionUpdateError, versionUpdateNotice, versionSwitchTarget, setVersionSwitchTarget, versionSwitchReason, setVersionSwitchReason, versionSwitchBusy, versionSwitchError, referenceUpdateVersions, referenceUpdateVersionId, setReferenceUpdateVersionId, referenceUpdateOldConfirmed, setReferenceUpdateOldConfirmed, referenceUpdateLoading, versionDocument, versionReferenceSource, displayedVersions, versionDataSourceId, currentSyncRuns } = state;
  const { chooseUpdateFile, cancelFileUpdate, updateCurrentFileVersion, updateCurrentReferenceVersion, requestVersionSwitch, confirmVersionSwitch } = actions;
  const activeVersion = displayedVersions.find((version) => version.status === "active");
  const activeVersionLabel = activeVersion?.label;
  const currentFileName = (activeVersion ?? displayedVersions[0])?.fileName;
  const updateBlocked = displayedVersions.some((version) => versionBlocksUpdate(version.status));
  const nextVersion = nextVersionLabel(displayedVersions.map((version) => version.label));

  function renderProjectVersionModals() {
    const { canEditLifecycle, canUpdateSource, canUpdateReference, canSyncSource, format, locale, localize, syncRunLoading, refreshDataSourceSyncRuns, syncNow, t } = deps;
    return (
      <>
      {versionDocument ? (
        <Modal onEscape={() => setVersionDocumentId(null)} aria-labelledby="version-modal-title" className="modal-panel version-modal">
            <div className="modal-header">
              <div>
                <p className="eyebrow">{versionDocument.title}</p>
                <h2 id="version-modal-title">{t("projectImportVersionManagement")}</h2>
              </div>
              <button className="icon-button" onClick={() => setVersionDocumentId(null)} type="button" aria-label={t("projectImportCloseVersionModal")}>
                <X size={18} />
              </button>
            </div>
            <div className="current-version-card">
              <div className="current-version-primary">
                <span>{t("projectImportCurrentVersion")}</span>
                <strong>{normalizeVersion(versionDocument.version)}</strong>
                <StatusBadge status={versionDocument.versionStatus} />
              </div>
              <div className="current-version-roles">
                {versionDocument.versions.find((version) => version.status === "active") ? <span className="version-role-active"><CheckCircle2 size={16} /> {t("statusActive")}{t("labelColon")}{versionDocument.versions.find((version) => version.status === "active")?.label}</span> : null}
                {versionDocument.versions.find((version) => isWorkingVersion(version.status)) ? <span className="version-role-working"><Clock3 size={16} /> {t("projectImportWorkingVersion")}{t("labelColon")}{versionDocument.versions.find((version) => isWorkingVersion(version.status))?.label}</span> : null}
              </div>
            </div>
            {versionUpdateNotice ? <div className="reference-result compact"><CheckCircle2 size={18} /><span><strong>{localize(versionUpdateNotice)}</strong></span></div> : null}
            {versionUpdateError ? <FeedbackMessage tone="error"><strong>{localize(versionUpdateError)}</strong></FeedbackMessage> : null}
            {versionDocument.sourceType === FILE_UPLOAD_SOURCE && canUpdateSource ? (
              <div className="version-update-action">
                <div><strong>{t("projectImportUpdateDocument")}</strong><small id="version-update-help">{t(updateBlocked ? "documentUpdateWorkingVersionExists" : "projectImportUpdateDocumentHelp")}</small></div>
                {/* UIFIX541-021: the visible button is the only keyboard stop; the native picker stays out of the Tab order. */}
                <input
                  ref={updateFileInputRef}
                  aria-hidden="true"
                  className="sr-only"
                  tabIndex={-1}
                  disabled={updateBlocked}
                  onChange={(event) => { chooseUpdateFile(event.target.files?.[0]); event.target.value = ""; }}
                  type="file"
                />
                <button aria-describedby="version-update-help" className="action-button secondary" disabled={updateBlocked || versionUpdateBusy} onClick={() => updateFileInputRef.current?.click()} ref={updateFileButtonRef} type="button">
                  <UploadCloud size={16} /> {t("projectImportChooseUpdateFile")}
                </button>
              </div>
            ) : null}
            {updateFile && canUpdateSource && !updateBlocked ? (
              <FeedbackMessage tone="info" title={t("projectImportUpdateConfirmTitle")} actions={<>
                <button className="action-button secondary" disabled={versionUpdateBusy} onClick={cancelFileUpdate} type="button">{t("cancel")}</button>
                <button className="action-button" disabled={versionUpdateBusy} onClick={() => { void updateCurrentFileVersion(); }} type="button">{versionUpdateBusy ? t("projectImportSubmitting") : format("projectImportUpdateConfirmSubmit", { version: nextVersion })}</button>
              </>}>
                <p>{t("projectImportUpdateConfirmSource")}{t("labelColon")}{[sourceTypeLabel(versionDocument, t, format), currentFileName].filter(Boolean).join(" · ")}</p>
                <p>{t("projectImportUpdateConfirmFile")}{t("labelColon")}{updateFile.name}</p>
                <p>{t("projectImportUpdateConfirmActive")}{t("labelColon")}{activeVersionLabel ?? t("projectImportUpdateConfirmNoActive")}</p>
                <p>{t("projectImportUpdateConfirmNext")}{t("labelColon")}{nextVersion}</p>
              </FeedbackMessage>
            ) : null}
            {isServiceDocument(versionDocument) ? <div className="version-sync-action"><div><FolderSync size={18} /><span><strong>{t("projectImportDataServiceSync")}</strong><small>{canSyncSource === false ? t("projectImportMissingSyncPermission") : t("projectImportDataServiceSyncHelp")}</small></span></div><button className="action-button secondary" disabled={canSyncSource === false || getSourceState(versionDocument) === "syncing"} onClick={() => { void syncNow(versionDocument, syncPolling.current?.signal); }} title={canSyncSource === false ? t("projectImportMissingSyncPermission") : undefined} type="button"><FolderSync size={16} /> {getSourceState(versionDocument) === "syncing" ? t("projectImportSyncingEllipsis") : t("syncNow")}</button></div> : null}
            {isServiceDocument(versionDocument) && getSourceState(versionDocument) === "sync_failed" && versionDocument.pipeline.error ? <FeedbackMessage tone="error"><strong>{localize(versionDocument.pipeline.error)}</strong></FeedbackMessage> : null}
            {"serviceSource" in versionDocument && versionDocument.serviceSource ? <div className="service-refresh-detail"><span>{t("projectImportServiceSource")}{t("labelColon")}{serviceTypeLabel(versionDocument.serviceSource.serviceType, t)}</span><span>{t("projectImportServiceLocation")}{t("labelColon")}{versionDocument.serviceSource.location}</span><span>{t("projectImportServiceSchedule")}{t("labelColon")}{versionDocument.serviceSource.scheduleMode === "cron" ? `${versionDocument.serviceSource.cronExpression} · ${versionDocument.serviceSource.timezone}` : t("projectImportOneTime")}</span></div> : null}
            {versionDataSourceId ? (
              <>
                <div className="version-list-heading">
                  <strong>{t("projectImportSyncHistory")}</strong>
                  <button className="text-link" disabled={syncRunLoading[versionDataSourceId]} onClick={() => { void refreshDataSourceSyncRuns(versionDataSourceId); }} type="button">
                    <RotateCcw size={16} /> {syncRunLoading[versionDataSourceId] ? t("projectImportRefreshing") : t("projectImportRefresh")}
                  </button>
                </div>
                <div className="version-list">
                  {currentSyncRuns.length > 0 ? currentSyncRuns.slice(0, 5).map((run) => (
                    <article className="version-row" key={run.id}>
                      <div>
                        <strong>{syncRunLabel(run.status, t)} · {run.trigger_type === "scheduled" ? t("projectImportScheduled") : t("projectImportManual")}</strong>
                        <small>{syncRunStep(run, t)} · {formatSyncDate(run.completed_at ?? run.started_at ?? run.created_at, locale)}</small>
                      </div>
                      <StatusBadge status={run.status === "success" || run.status === "unchanged" ? "completed" : run.status === "failed" ? "failed" : "running"} />
                    </article>
                  )) : (
                    <div className="empty-state">{syncRunLoading[versionDataSourceId] ? t("projectImportLoadingSyncRuns") : t("projectImportNoSyncRuns")}</div>
                  )}
                </div>
              </>
            ) : null}
            {versionReferenceSource ? (
              <div className="reference-source-detail">
                <div className="reference-source-heading"><Layers3 size={18} /><span><strong>{t("projectImportReferenceSource")}</strong><small>{versionReferenceSource.hasAccess ? t("projectImportReferenceSourceAccessible") : t("projectImportReferenceSourceSnapshot")}</small></span></div>
                <dl><div><dt>{t("projectImportReferenceProject")}</dt><dd>{versionReferenceSource.projectName}</dd></div><div><dt>{t("projectImportReferenceDocument")}</dt><dd>{versionReferenceSource.documentName}</dd></div><div><dt>{t("projectImportCurrentReferenceVersion")}</dt><dd>{versionReferenceSource.snapshotVersion}</dd></div><div><dt>{t("projectImportLatestActive")}</dt><dd>{versionReferenceSource.latestActiveVersion}</dd></div><div><dt>{t("projectImportReferenceEvents")}</dt><dd>{versionReferenceSource.pendingEventCount ?? 0}</dd></div></dl>
              </div>
            ) : null}
            {versionReferenceSource?.referenceId && canUpdateReference ? (
              <div className="version-sync-action">
                <div><Layers3 size={18} /><span><strong>{t("projectImportReferenceUpdateVersion")}</strong><small>{t(updateBlocked ? "documentUpdateWorkingVersionExists" : "projectImportReferenceUpdateVersionHelp")}</small></span></div>
                <div className="version-reference-update-controls">
                  <ReferenceVersionSelect documentTitle={versionDocument.title} disabled={!versionReferenceSource.hasAccess || updateBlocked || referenceUpdateLoading || versionUpdateBusy} loading={referenceUpdateLoading} value={referenceUpdateVersionId} versions={referenceUpdateVersions} description={[
                    format("referenceVersionCurrentSnapshot", { version: versionReferenceSource.snapshotVersion }),
                    !versionReferenceSource.hasAccess ? t("referenceVersionNoAccess") : referenceUpdateLoading ? t("loadingData") : versionUpdateBusy ? t("referenceVersionUpdating") : t(updateBlocked ? "documentUpdateWorkingVersionExists" : "projectImportReferenceUpdateVersionHelp")
                  ].join(" ")} onChange={value => { setReferenceUpdateVersionId(value); setReferenceUpdateOldConfirmed(false); }} />
                  {referenceUpdateVersions.find((version) => version.id === referenceUpdateVersionId)?.status !== "active" && referenceUpdateVersionId ? (
                    <label className="field-note reference-old-confirm">
                      <input checked={referenceUpdateOldConfirmed} onChange={(event) => setReferenceUpdateOldConfirmed(event.target.checked)} type="checkbox" />
                      {t("projectImportReferenceOldVersionConfirm")}
                    </label>
                  ) : null}
                  <button className="action-button secondary" disabled={!versionReferenceSource.hasAccess || updateBlocked || !referenceUpdateVersionId || versionUpdateBusy} onClick={() => { void updateCurrentReferenceVersion(); }} type="button"><RotateCcw size={16} /> {versionUpdateBusy ? t("projectImportSubmitting") : t("projectImportUpdateReference")}</button>
                </div>
              </div>
            ) : null}
            {versionReferenceSource?.pendingEventCount ? <FeedbackMessage tone="warning" title={format("projectImportReferencePendingEvents", { count: versionReferenceSource.pendingEventCount })}>{t("projectImportReferencePendingEventsHelp")}</FeedbackMessage> : null}
            {versionReferenceSource && !versionReferenceSource.pendingEventCount && versionReferenceSource.latestActiveVersion !== versionReferenceSource.snapshotVersion ? <FeedbackMessage tone="warning" title={t("projectImportReferenceNewVersionTitle")}>{format("projectImportReferenceNewVersionHelp", { snapshot: versionReferenceSource.snapshotVersion, latest: versionReferenceSource.latestActiveVersion })}</FeedbackMessage> : null}
            <div className="version-list-heading"><strong>{t("projectImportVersionHistory")}</strong><small>{t("projectImportVersionHistoryHelp")}</small></div>
            <div className="version-list">
              {displayedVersions.map((version) => {
                const activeVersion = version.status === "active";
                const switchableVersion = version.status === "inactive";
                const canSwitchVersion = canEditLifecycle && switchableVersion;
                return (
                  <article className="version-row" key={version.id}>
                    <div>
                      <strong>{version.label}</strong>
                      <small>{displayDateTime(version.createdAt, locale)} · {version.author}</small>
                    </div>
                    <StatusBadge status={version.status} />
                    <button
                      className="action-button secondary"
                      disabled={!canSwitchVersion || versionSwitchBusy}
                      onClick={() => requestVersionSwitch(version)}
                      title={!canEditLifecycle ? t("projectImportMissingLifecyclePermission") : !switchableVersion && !activeVersion ? t("projectImportVersionSwitchBlocked") : undefined}
                      type="button"
                    >
                      {activeVersion ? t("projectImportCurrentVersionBadge") : canSwitchVersion ? t("projectImportSwitchActiveVersion") : t("projectImportVersionSwitchBlocked")}
                    </button>
                  </article>
                );
              })}
            </div>
          </Modal>
      ) : null}

      {versionSwitchTarget ? (
        <Modal onEscape={() => { if (!versionSwitchBusy) setVersionSwitchTarget(null); }} onBackdropMouseDown={() => { if (!versionSwitchBusy) setVersionSwitchTarget(null); }} aria-labelledby="version-switch-title" className="modal-panel warning-modal" role="alertdialog">
            <div className="modal-header">
              <div><p className="eyebrow">{versionSwitchTarget.document.title}</p><h2 id="version-switch-title">{t("projectImportSwitchActiveTitle")}</h2></div>
              <button aria-label={t("projectImportCloseVersionSwitchWarning")} className="icon-button" disabled={versionSwitchBusy} onClick={() => setVersionSwitchTarget(null)} type="button"><X size={18} /></button>
            </div>
            <div className="warning-body"><ListRestart size={24} /><div><strong>{versionSwitchTarget.version.label}</strong><small>{t("projectImportSwitchActiveHelp")}</small></div></div>
            {versionSwitchError ? <FeedbackMessage tone="error"> {localize(versionSwitchError)}</FeedbackMessage> : null}
            {versionSwitchTarget.affected ? <AffectedProjects affected={versionSwitchTarget.affected} /> : versionSwitchError ? null : <small className="field-note" role="status">{t("projectImportImpactLoading")}</small>}
            <label className="field-stack">
              <span>{t("projectImportSwitchActiveReason")}</span>
              <textarea disabled={versionSwitchBusy} onChange={(event) => setVersionSwitchReason(event.target.value)} value={versionSwitchReason} />
            </label>
            <div className="modal-actions">
              <button className="action-button secondary" disabled={versionSwitchBusy} onClick={() => setVersionSwitchTarget(null)} type="button">{t("cancel")}</button>
              <button className="action-button" disabled={versionSwitchBusy || !versionSwitchTarget.affected || !versionSwitchReason.trim()} onClick={() => { void confirmVersionSwitch(); }} type="button">{versionSwitchBusy ? t("projectImportSubmitting") : t("projectImportConfirmSwitchActive")}</button>
            </div>
          </Modal>
      ) : null}
      </>
    );
  }

  return { renderProjectVersionModals };
}
