"use client";

import { isNativeOcrModel } from "@/lib/nativeOcrModels";
import { DropdownSelect } from "@/components/DropdownSelect";

import { FeedbackField, FeedbackMessage } from "@/components/FeedbackMessage";
import Link from "next/link";
import { Modal } from "@/components/Modal";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { AlertTriangle, Archive, ArrowRight, ArrowUpDown, BrainCircuit, Tags, ExternalLink, FileCheck2, Files, FileText, FolderKanban, Layers, LoaderCircle, MoreHorizontal, Plus, RefreshCw, Search, Settings, SlidersHorizontal, UserRound, Workflow, X } from "lucide-react";
import { AppShell, ForbiddenState, ToneBadge, type BadgeTone } from "@/components/AppShell";
import { tabIndexForKey } from "@/lib/workspaceNavigation";
import { useAuth } from "@/components/AuthProvider";
import { archiveProject, createProject, getProjectArchiveImpact, getProjectStatusCounts, listModels, listProjectsPage, retryProjectArchiveCleanup, type AIModelResponse, type ApiError, type ProjectArchiveImpactResponse, type ProjectListPage, type ProjectResponse, type ProjectStatusCounts } from "@/lib/api";
import { formatCount } from "@/lib/numberFormat";
import { projectColorClass } from "@/lib/projectColor";
import { formatDateTime } from "@/lib/dateFormat";
import { Pagination } from "@/components/Pagination";
import { useReadResource } from "@/lib/useReadResource";
import { useI18n } from "@/lib/i18nClient";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { modelPairKey, pairedEmbeddingModelIds } from "@/lib/modelPairing";
import { formatList } from "@/lib/listFormat";
import { archiveImpactForTarget, defaultProjectModelIds } from "@/lib/projectCreation";

const tabs = [
  { id: "active", labelKey: "projectsTabAll" },
  { id: "archived", labelKey: "projectsTabArchived" }
] as const;

const PROJECT_PAGE_SIZE = 12;
type ProjectRoleFilter = "owner" | "editor" | "viewer";
type ProjectModelFilter = "all" | "complete" | "incomplete";
type ProjectSort = "updated_desc" | "updated_asc" | "name_asc" | "name_desc";
// CHG-495 M09: status chips beside the tabs. "Deactivated" is the derived status of archived projects (D495-08),
// so its chip opens the archived tab; the other chips filter the project list with `derived_status=`.
type ProjectStatusFilter = "all" | "processing" | "published" | "draft";
const statusFilters: ProjectStatusFilter[] = ["all", "processing", "published", "draft"];
const derivedStatusTone: Record<string, BadgeTone> = { processing: "info", published: "accent", draft: "neutral", deactivated: "neutral" };
const archiveCleanupTone: Record<string, BadgeTone> = { queued: "neutral", running: "info", completed: "accent", failed: "danger" };

export default function ProjectsPage() {
  const { locale, t, format } = useI18n();
  const { apiFetch, can } = useAuth();
  const canView = can("Menu", "KnowledgeProjects", "view");
  const canCreate = can("Menu", "KnowledgeProjects", "create");
  const canManageModels = can("System", "AI", "view"); // CHG-513
  const [activeTab, setActiveTab] = useState<"active" | "archived">("active");
  // UIFIX552-003: list tabs follow the approval workbench pattern (roving tabIndex, arrow/Home/End keys, tab ↔ panel ids).
  const tabGroupId = useId();
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const [isCreateOpen, setIsCreateOpen] = useState(false);
  const [actionError, setError] = useState<ApiError | Error | null>(null);
  const [createError, setCreateError] = useState<ApiError | Error | null>(null);
  const [nameInvalid, setNameInvalid] = useState(false);
  const nameInputRef = useRef<HTMLInputElement>(null);
  const [creating, setCreating] = useState(false);
  const [archiveTarget, setArchiveTarget] = useState<ProjectResponse | null>(null);
  const [archiveImpactRead, setArchiveImpact] = useState<ProjectArchiveImpactResponse | null>(null);
  const archiveRequest = useRef(0);
  const [archiveConfirmation, setArchiveConfirmation] = useState("");
  const [archiveError, setArchiveError] = useState<ApiError | Error | null>(null);
  const [loadingArchiveImpact, setLoadingArchiveImpact] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const [retryingArchiveId, setRetryingArchiveId] = useState<string | null>(null);
  const [searchInput, setSearchInput] = useState("");
  const [query, setQuery] = useState("");
  const [filterOpen, setFilterOpen] = useState(false);
  const [roleFilters, setRoleFilters] = useState<ProjectRoleFilter[]>([]);
  const [draftRoleFilters, setDraftRoleFilters] = useState<ProjectRoleFilter[]>([]);
  const [modelFilter, setModelFilter] = useState<ProjectModelFilter>("all");
  const [draftModelFilter, setDraftModelFilter] = useState<ProjectModelFilter>("all");
  const [pdfFilter, setPdfFilter] = useState<"all" | ProjectResponse["pdf_model_state"]>("all");
  const [draftPdfFilter, setDraftPdfFilter] = useState<"all" | ProjectResponse["pdf_model_state"]>("all");
  const [projectSort, setProjectSort] = useState<ProjectSort>("updated_desc");
  const [statusFilter, setStatusFilter] = useState<ProjectStatusFilter>("all");
  const [menuProjectId, setMenuProjectId] = useState<string | null>(null);
  const [countsVersion, setCountsVersion] = useState(0);
  const [page, setPage] = useState(1);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  // OPT424-035: the project page and the model list are read resources. The project read is bound to
  // the tab, search, filters, sort and page; a page beyond the last one moves to the last page.
  const projectQuery = useMemo(() => ({ status: activeTab, q: query, roles: roleFilters, modelState: modelFilter === "all" ? undefined : modelFilter,
    pdfModelState: pdfFilter === "all" ? undefined : pdfFilter, derivedStatus: activeTab === "active" && statusFilter !== "all" ? [statusFilter] : undefined,
    sort: projectSort, offset: (page - 1) * PROJECT_PAGE_SIZE, limit: PROJECT_PAGE_SIZE }), [activeTab, query, roleFilters, modelFilter, pdfFilter, statusFilter, projectSort, page]);
  const readProjects = useCallback((signal: AbortSignal) => listProjectsPage(apiFetch, { ...projectQuery, signal }), [apiFetch, projectQuery]);
  const projectsRead = useReadResource<ProjectListPage>(readProjects, projectQuery, canView, {
    onData: (result) => {
      const lastAvailablePage = Math.max(1, Math.ceil(result.total / PROJECT_PAGE_SIZE));
      if (page > lastAvailablePage) setPage(lastAvailablePage);
    },
  });
  const totalProjects = projectsRead.data?.total ?? 0;
  const projects = useMemo(() => projectsRead.data && page <= Math.max(1, Math.ceil(projectsRead.data.total / PROJECT_PAGE_SIZE)) ? projectsRead.data.items : [], [projectsRead.data, page]);
  const loading = canView && projectsRead.status === "loading";
  const error = actionError ?? (projectsRead.status === "error" ? projectsRead.error as ApiError | Error : null);
  const refreshProjects = () => { setError(null); void projectsRead.reload(); };
  // CHG-495 UIRD-API-002: chip counts and the header summary; reread after create, archive and cleanup retry.
  const readCounts = useCallback((signal: AbortSignal) => getProjectStatusCounts(apiFetch, signal), [apiFetch]);
  const countsRead = useReadResource<ProjectStatusCounts>(readCounts, countsVersion, canView, { keepData: true });
  const counts = countsRead.data;
  const readModels = useCallback((signal: AbortSignal) => listModels(apiFetch, undefined, signal), [apiFetch]);
  const modelsRead = useReadResource<AIModelResponse[]>(readModels, "project-create-models", canCreate, {
    keepData: true,
    onData: (modelRows) => {
      const isEligible = (model: AIModelResponse) => model.is_active && !model.deleted_at;
      const defaults = defaultProjectModelIds(modelRows);
      setLlmModelId((current) => modelRows.some((model) => model.id === current && model.model_type.toLowerCase() === "chat" && isEligible(model)) ? current : defaults.chat);
      setEmbeddingModelId((current) => modelRows.some((model) => model.id === current && model.model_type.toLowerCase() === "embedding" && isEligible(model)) ? current : defaults.embedding);
      setOcrModelId((current) => modelRows.some((model) => model.id === current && model.model_type.toLowerCase() === "ocr" && isNativeOcrModel(model)) ? current : defaults.ocr);
      // CHG-510 TAGM510-002: the system default Tagging model is preselected.
      setTaggingModelId((current) => modelRows.some((model) => model.id === current && model.model_type === "Tagging" && isEligible(model)) ? current : defaults.tagging);
    },
  });
  const models = useMemo(() => modelsRead.data ?? [], [modelsRead.data]);
  const modelLoadState: "idle" | "loading" | "ready" | "error" = !canCreate ? "idle" : modelsRead.status;
  const modelLoadError = modelsRead.status === "error" ? modelsRead.error as ApiError | Error : null;
  const chatModels = useMemo(() => models.filter((model) => model.model_type.toLowerCase() === "chat"), [models]);
  const embeddingModels = useMemo(() => models.filter((model) => model.model_type.toLowerCase() === "embedding"), [models]);
  const ocrModels = useMemo(() => models.filter((model) => model.model_type.toLowerCase() === "ocr"), [models]);
  const activeChatModels = useMemo(() => chatModels.filter((model) => model.is_active && !model.deleted_at), [chatModels]);
  const activeEmbeddingModels = useMemo(() => embeddingModels.filter((model) => model.is_active && !model.deleted_at), [embeddingModels]);
  const activeOcrModels = useMemo(() => ocrModels.filter(isNativeOcrModel), [ocrModels]);
  const activeTaggingModels = useMemo(() => models.filter((model) => model.model_type === "Tagging" && model.is_active && !model.deleted_at), [models]);
  const [taggingModelId, setTaggingModelId] = useState("");
  const [llmModelId, setLlmModelId] = useState("");
  const [embeddingModelId, setEmbeddingModelId] = useState("");
  const [ocrModelId, setOcrModelId] = useState("");
  const filterControlRef = useRef<HTMLDivElement>(null);
  const filterButtonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setQuery(searchInput.trim());
      setPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (!filterOpen) return;
    function handlePointerDown(event: PointerEvent) {
      if (event.target instanceof Node && !filterControlRef.current?.contains(event.target)) setFilterOpen(false);
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      setFilterOpen(false);
      window.requestAnimationFrame(() => filterButtonRef.current?.focus());
    }
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [filterOpen]);

  const modelStateLabel = (active: boolean) => active ? t("systemEnabled") : t("systemDisabled");
  const errorMessage = (operationalError: ApiError | Error | null, fallbackKey?: "apiGenericError") => operationalErrorMessage(operationalError, t, format, fallbackKey);
  const selectedLlmModel = useMemo(() => activeChatModels.find((model) => model.id === llmModelId) ?? null, [activeChatModels, llmModelId]);
  const explicitPairedEmbeddingIds = selectedLlmModel ? pairedEmbeddingModelIds(selectedLlmModel) : [];
  const selectedLlmPairKey = selectedLlmModel ? modelPairKey(selectedLlmModel) : "";
  const pairedEmbeddingModels = selectedLlmModel
    ? explicitPairedEmbeddingIds.length
      ? activeEmbeddingModels.filter((model) => explicitPairedEmbeddingIds.includes(model.id))
      : activeEmbeddingModels.filter((model) => modelPairKey(model) === selectedLlmPairKey)
    : activeEmbeddingModels;
  const hasActivePairedEmbeddingModel = pairedEmbeddingModels.length > 0;
  const pairedDefaultEmbeddingModel = pairedEmbeddingModels.find((model) => model.is_default) ?? pairedEmbeddingModels[0];
  const effectiveEmbeddingModelId = pairedEmbeddingModels.some((model) => model.id === embeddingModelId) ? embeddingModelId : pairedDefaultEmbeddingModel?.id ?? "";
  const hasCompatibleModelPair = activeChatModels.some((chatModel) => {
    const explicitIds = pairedEmbeddingModelIds(chatModel);
    return explicitIds.length
      ? activeEmbeddingModels.some((embeddingModel) => explicitIds.includes(embeddingModel.id))
      : activeEmbeddingModels.some((embeddingModel) => modelPairKey(embeddingModel) === modelPairKey(chatModel));
  });
  const missingModelTypes = [
    !activeChatModels.length ? t("projectsModelTypeChat") : null,
    !activeEmbeddingModels.length ? t("projectsModelTypeEmbedding") : null,
    // CHG-426 REL426-013: a native PDF OCR model is required to create a project.
    !activeOcrModels.length ? t("projectsModelTypeOcr") : null,
    // CHG-510 TAGM510-002 (D510-10): a Tagging model is required to create a project.
    !activeTaggingModels.length ? t("projectsModelTypeTagging") : null,
  ].filter((value): value is string => Boolean(value));
  const missingModelList = new Intl.ListFormat(locale === "zh" ? "zh-Hant" : "en", { style: "long", type: "conjunction" }).format(missingModelTypes);
  const modelReadinessBlocked = modelLoadState !== "ready" || missingModelTypes.length > 0 || !hasCompatibleModelPair;
  const selectionBlocked = !selectedLlmModel || !hasActivePairedEmbeddingModel || !ocrModelId || !effectiveEmbeddingModelId || !taggingModelId;
  const createDisabled = !canCreate || creating || modelReadinessBlocked || selectionBlocked;
  const readinessIsReason = canCreate && !creating && modelReadinessBlocked;
  const createDisabledDescription = !canCreate ? t("apiForbidden") : creating ? t("projectsCreating") : t("projectsCreateSelectModels");
  const createReasonId = createDisabled ? readinessIsReason ? "project-model-readiness" : "project-create-disabled-reason" : undefined;

  async function submitProject() {
    if (creating) return;
    setCreateError(null);
    if (!name.trim()) {
      setNameInvalid(true);
      nameInputRef.current?.focus();
      return;
    }
    setNameInvalid(false);
    if (modelReadinessBlocked || !llmModelId || !effectiveEmbeddingModelId || !ocrModelId || !taggingModelId) {
      setCreateError(Object.assign(new Error("project_model_configuration_required"), { status: 422, code: "project_model_configuration_required" }) as ApiError);
      return;
    }
    if (!selectedLlmModel || !hasActivePairedEmbeddingModel) {
      setCreateError(Object.assign(new Error("project_model_pair_required"), { status: 422, code: "project_model_pair_required" }) as ApiError);
      return;
    }
    setCreating(true);
    try {
      await createProject(apiFetch, {
        name: name.trim(),
        description: description.trim() || null,
        llm_model_id: llmModelId,
        embedding_model_id: effectiveEmbeddingModelId,
        ocr_model_id: ocrModelId,
        tagging_model_id: taggingModelId
      });
      setIsCreateOpen(false);
      setName("");
      setDescription("");
      // CHG-538 UIFIX538-010: the next "new project" starts with the default OCR model again, not an empty choice.
      setOcrModelId(defaultProjectModelIds(models).ocr);
      setActiveTab("active");
      setPage(1);
      void projectsRead.reload();
      setCountsVersion((current) => current + 1);
    } catch (caught) {
      setCreateError(caught as ApiError | Error);
    } finally {
      setCreating(false);
    }
  }

  // CHG-538 UIFIX538-005: only the impact read for the current target is shown and confirmed.
  const archiveImpact = archiveImpactForTarget(archiveTarget, archiveImpactRead);

  async function openArchive(project: ProjectResponse) {
    if (!project.capabilities.can_archive_project) return;
    const request = ++archiveRequest.current;
    setArchiveTarget(project);
    setArchiveImpact(null);
    setArchiveConfirmation("");
    setArchiveError(null);
    setLoadingArchiveImpact(true);
    try {
      const impact = await getProjectArchiveImpact(apiFetch, project.id);
      if (request === archiveRequest.current) setArchiveImpact(impact);
    } catch (caught) {
      if (request === archiveRequest.current) setArchiveError(caught as ApiError | Error);
    } finally {
      if (request === archiveRequest.current) setLoadingArchiveImpact(false);
    }
  }

  function closeArchive() {
    if (archiving) return;
    archiveRequest.current += 1;
    setLoadingArchiveImpact(false);
    setArchiveTarget(null);
    setArchiveImpact(null);
    setArchiveConfirmation("");
    setArchiveError(null);
  }

  async function confirmArchive() {
    if (!archiveTarget || !archiveImpact || archiveConfirmation !== archiveTarget.name) return;
    setArchiving(true);
    setArchiveError(null);
    try {
      await archiveProject(apiFetch, archiveTarget.id, { lock_version: archiveImpact.lock_version, confirmation_name: archiveConfirmation });
      setArchiveTarget(null);
      setArchiveImpact(null);
      setArchiveConfirmation("");
      setActiveTab("archived");
      setPage(1);
      setCountsVersion((current) => current + 1);
    } catch (caught) {
      setArchiveError(caught as ApiError | Error);
    } finally {
      setArchiving(false);
    }
  }

  async function retryArchiveCleanup(project: ProjectResponse) {
    if (!project.capabilities.can_retry_archive_cleanup) return;
    setRetryingArchiveId(project.id);
    setError(null);
    try {
      await retryProjectArchiveCleanup(apiFetch, project.id);
      void projectsRead.reload();
      setCountsVersion((current) => current + 1);
    } catch (caught) {
      setError(caught as ApiError | Error);
    } finally {
      setRetryingArchiveId(null);
    }
  }

  function changeTab(tab: "active" | "archived") {
    setActiveTab(tab);
    setPage(1);
  }

  function changeStatusFilter(status: ProjectStatusFilter) {
    setStatusFilter(status);
    setActiveTab("active");
    setPage(1);
  }

  useEffect(() => {
    if (!menuProjectId) return;
    function handlePointerDown(event: PointerEvent) {
      if (event.target instanceof Element && !event.target.closest(`[data-project-menu="${menuProjectId}"]`)) setMenuProjectId(null);
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      const trigger = document.querySelector<HTMLButtonElement>(`[data-project-menu="${menuProjectId}"] > button`);
      setMenuProjectId(null);
      window.requestAnimationFrame(() => trigger?.focus());
    }
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [menuProjectId]);

  function openFilters() {
    setDraftRoleFilters(roleFilters);
    setDraftModelFilter(modelFilter);
    setDraftPdfFilter(pdfFilter);
    setFilterOpen(true);
  }

  function toggleDraftRole(role: ProjectRoleFilter) {
    setDraftRoleFilters((current) => current.includes(role) ? current.filter((value) => value !== role) : [...current, role]);
  }

  function applyFilters() {
    setRoleFilters(draftRoleFilters);
    setModelFilter(draftModelFilter);
    setPdfFilter(draftPdfFilter);
    setPage(1);
    setFilterOpen(false);
    window.requestAnimationFrame(() => filterButtonRef.current?.focus());
  }

  function clearFilters() {
    setDraftRoleFilters([]);
    setDraftModelFilter("all");
    setDraftPdfFilter("all");
    setPdfFilter("all");
    setRoleFilters([]);
    setModelFilter("all");
    setPage(1);
    setFilterOpen(false);
    window.requestAnimationFrame(() => filterButtonRef.current?.focus());
  }

  const activeFilterCount = roleFilters.length + (modelFilter === "all" ? 0 : 1) + (pdfFilter === "all" ? 0 : 1);
  const totalPages = Math.max(1, Math.ceil(totalProjects / PROJECT_PAGE_SIZE));
  const resultFirst = totalProjects ? (page - 1) * PROJECT_PAGE_SIZE + 1 : 0;
  const resultLast = Math.min(page * PROJECT_PAGE_SIZE, totalProjects);
  const hasDiscoveryCriteria = Boolean(query || activeFilterCount || (activeTab === "active" && statusFilter !== "all"));
  const statusCount = (status: ProjectStatusFilter) => counts ? status === "all" ? counts.total - counts.deactivated : counts[status] : null;

  function projectAuthorityLabel(project: ProjectResponse) {
    if (project.is_owner) return t("projectsAuthorityOwner");
    if (project.capabilities.can_archive_project || project.capabilities.can_retry_archive_cleanup) return t("projectsAuthorityArchivePermission");
    if (project.current_user_project_roles.includes("editor")) return t("projectsAuthorityEditor");
    return t("projectsAuthorityViewer");
  }


  function projectActivity(project: ProjectResponse) {
    const value = project.last_activity_at ?? project.archived_at;
    return formatDateTime(value, locale, "—");
  }

  function openCreate() {
    setCreateError(null);
    setNameInvalid(false);
    setIsCreateOpen(true);
  }

  function clearDiscovery() {
    setSearchInput("");
    setQuery("");
    setStatusFilter("all");
    clearFilters();
  }

  const createButton = <button className="action-button project-create-trigger" aria-describedby={!canCreate ? "project-create-unavailable" : undefined} disabled={!canCreate} onClick={openCreate} type="button">
    <Plus size={16} /> {t("projectsCreateProject")}
  </button>;
  const headerSummary = counts ? format("projectsHeaderSummary", { projects: formatCount(counts.total, locale), documents: formatCount(counts.published_document_total, locale) }) : undefined;

  return (
    <AppShell title={t("dashboard")} subtitle={canView ? headerSummary : undefined} actions={canView ? <div className="project-create-action">
      {createButton}
      {!canCreate ? <small className="project-create-reason" id="project-create-unavailable">{t("apiForbidden")}</small> : null}
    </div> : undefined}>
      {!canView ? <ForbiddenState /> : <>
        <div className="project-list-bar">
          <div aria-label={t("projectsTabsLabel")} className="ws-tabs" role="tablist">
            {tabs.map((tab, index) => <button aria-controls={`${tabGroupId}-panel`} aria-selected={activeTab === tab.id} className="ws-tab" id={`${tabGroupId}-${tab.id}`} key={tab.id} onClick={() => changeTab(tab.id)} onKeyDown={event => {
              const next = tabIndexForKey(event.key, index, tabs.length);
              if (next === null) return;
              event.preventDefault(); changeTab(tabs[next].id); tabRefs.current[next]?.focus();
            }} ref={node => { tabRefs.current[index] = node; }} role="tab" tabIndex={activeTab === tab.id ? 0 : -1} type="button">
              {t(tab.labelKey)}{tab.id === "archived" && counts ? <span className="ws-tab-count">{formatCount(counts.deactivated, locale)}</span> : null}
            </button>)}
          </div>
          <div aria-label={t("projectsStatusFilterLabel")} className="ws-segmented project-status-filter" role="group">
            {statusFilters.map((status) => <button aria-pressed={activeTab === "active" && statusFilter === status} key={status} onClick={() => changeStatusFilter(status)} type="button">
              {t(status === "all" ? "projectsStatusAll" : `projectsDerivedStatus_${status}`)}{statusCount(status) !== null ? <span>{formatCount(statusCount(status) ?? 0, locale)}</span> : null}
            </button>)}
            <button aria-pressed={activeTab === "archived"} onClick={() => changeTab("archived")} type="button">
              {t("projectsDerivedStatus_deactivated")}{counts ? <span>{formatCount(counts.deactivated, locale)}</span> : null}
            </button>
          </div>
        </div>

        <section aria-label={t("projectsDiscoveryTools")} className="project-discovery-toolbar">
          <label className="project-search-field">
            <Search aria-hidden="true" size={16} />
            <input aria-label={t("projectsSearchLabel")} onChange={(event) => setSearchInput(event.target.value)} placeholder={t("projectsSearchPlaceholder")} type="search" value={searchInput} />
            {searchInput ? <button aria-label={t("projectsClearSearch")} className="project-search-clear" onClick={() => setSearchInput("")} type="button"><X size={16} /></button> : null}
          </label>
          <div className="project-filter-control" ref={filterControlRef}>
            <button aria-expanded={filterOpen} className={activeFilterCount ? "action-button secondary project-tool-button active" : "action-button secondary project-tool-button"} onClick={() => filterOpen ? setFilterOpen(false) : openFilters()} ref={filterButtonRef} type="button"><SlidersHorizontal size={16} />{t("projectsFilter")}{activeFilterCount ? <span>{activeFilterCount}</span> : null}</button>
            {filterOpen ? <section aria-label={t("projectsFilter")} className="project-filter-popover">
              <fieldset><legend>{t("projectsRoleFilter")}</legend>{(["owner", "editor", "viewer"] as ProjectRoleFilter[]).map((role) => <label key={role}><input checked={draftRoleFilters.includes(role)} onChange={() => toggleDraftRole(role)} type="checkbox" /><span>{t(`projectsRole_${role}`)}</span></label>)}</fieldset>
              <fieldset><legend>{t("projectsModelFilter")}</legend>{(["all", "complete", "incomplete"] as ProjectModelFilter[]).map((state) => <label key={state}><input checked={draftModelFilter === state} name="project-model-filter" onChange={() => setDraftModelFilter(state)} type="radio" /><span>{t(`projectsModelFilter_${state}`)}</span></label>)}</fieldset>
              <label><span>{t("projectsPdfFilter")}</span><DropdownSelect onChange={(event) => setDraftPdfFilter(event.target.value as typeof draftPdfFilter)} value={draftPdfFilter}><option value="all">{t("projectsModelFilter_all")}</option>{(["configured", "not_configured", "invalid"] as const).map((state) => <option key={state} value={state}>{t(`projectsPdfModel_${state}`)}</option>)}</DropdownSelect></label>
              <footer><button className="text-link" onClick={clearFilters} type="button">{t("projectsClearFilters")}</button><button className="action-button" onClick={applyFilters} type="button">{t("projectsApplyFilters")}</button></footer>
            </section> : null}
          </div>
          <label className="project-sort-control"><ArrowUpDown aria-hidden="true" size={16} /><span className="sr-only">{t("projectsSortLabel")}</span><DropdownSelect aria-label={t("projectsSortLabel")} onChange={(event) => { setProjectSort(event.target.value as ProjectSort); setPage(1); }} value={projectSort}><option value="updated_desc">{t("projectsSortUpdatedDesc")}</option><option value="updated_asc">{t("projectsSortUpdatedAsc")}</option><option value="name_asc">{t("projectsSortNameAsc")}</option><option value="name_desc">{t("projectsSortNameDesc")}</option></DropdownSelect></label>
        </section>

        {activeTab === "archived" ? <p className="project-archived-note" role="note"><Archive aria-hidden="true" size={16} />{t("projectsArchivedNote")}</p> : null}

        <section aria-labelledby={`${tabGroupId}-${activeTab} project-list-title`} className="panel project-list-panel" id={`${tabGroupId}-panel`} role="tabpanel">
          <div className="panel-header">
            <h2 id="project-list-title">{t("projectsListTitle")}</h2>
            <span aria-live="polite" className="project-result-summary">{loading ? t("loadingData") : format("projectsResultSummary", { first: resultFirst, last: resultLast, total: totalProjects, count: totalProjects })}</span>
          </div>
          {loading ? <div className="project-list-loading" role="status" aria-label={t("loadingData")}>{[0, 1].map((index) => <span className="project-skeleton" key={index}><i /><i /><i /></span>)}</div> : null}
          {error ? <FeedbackMessage tone="error"><strong>{errorMessage(error)}</strong><button className="action-button secondary" onClick={refreshProjects} type="button"><RefreshCw size={16} />{t("retry")}</button></FeedbackMessage> : null}
          {!loading && !error && projects.length === 0 ? <div className="empty-state project-empty-state">
            <span className="project-empty-icon">{hasDiscoveryCriteria ? <Search aria-hidden="true" size={20} /> : <FolderKanban aria-hidden="true" size={20} />}</span>
            <strong>{hasDiscoveryCriteria ? t("projectsNoMatchingProjects") : t("projectsNoVisibleProjects")}</strong>
            {!hasDiscoveryCriteria && activeTab === "active" ? <p>{t("projectsEmptyHelp")}</p> : null}
            {hasDiscoveryCriteria ? <button className="action-button secondary" onClick={clearDiscovery} type="button"><X size={16} />{t("projectsClearDiscovery")}</button>
              : activeTab === "active" && canCreate ? <button className="action-button" onClick={openCreate} type="button"><Plus size={16} />{t("projectsCreateProject")}</button> : null}
          </div> : null}
          {projects.length ? <div className="project-grid">
            {projects.map((project) => {
              const archived = project.status === "archived";
              const owners = (project.owners ?? []).map((owner) => owner.display_name).filter(Boolean);
              return (
              <article className={`project-card${archived ? " archived" : ""}`} key={project.id}>
                <header className="project-card-header">
                  <span className="project-icon">{archived ? <Archive aria-hidden="true" size={18} /> : <FolderKanban aria-hidden="true" size={18} />}</span>
                  <div className="project-card-title">
                    <h3><span aria-hidden="true" className={`project-color-dot ${projectColorClass(project.id)}`} />{project.name}</h3>
                    <small>{archived ? format("projectsArchivedAt", { time: projectActivity(project) }) : format("projectsLastActivity", { time: projectActivity(project) })}</small>
                  </div>
                  {archived ? <span className="archived-project-lock">{t("projectsArchivedUnavailable")}</span>
                    : <span className={`project-authority-badge${project.is_owner ? " owner" : (project.capabilities.can_archive_project || project.capabilities.can_retry_archive_cleanup) ? " execute" : ""}`}>{projectAuthorityLabel(project)}</span>}
                </header>
                <p className="project-card-description">{project.description || t("projectsNoDescription")}</p>
                {owners.length ? <p className="project-card-owners"><UserRound aria-hidden="true" size={16} />{format("projectsOwnersLine", { names: formatList(owners, locale) })}</p> : null}
                {!archived ? <dl className="project-card-metrics">
                  <div><dt><Files aria-hidden="true" size={16} />{t("projectsDocumentCount")}</dt><dd>{formatCount(project.document_count, locale)}</dd></div>
                  <div><dt><FileCheck2 aria-hidden="true" size={16} />{t("projectsPublishedVersionCount")}</dt><dd>{formatCount(project.published_version_count, locale)}</dd></div>
                  <div><dt><Layers aria-hidden="true" size={16} />{t("projectsChunkCount")}</dt><dd>{formatCount(project.chunk_count ?? 0, locale)}</dd></div>
                  <div><dt><BrainCircuit aria-hidden="true" size={16} />{t("projectsModelCompleteness")}</dt><dd className={`project-model-state${project.model_configuration_state === "ready" && project.pdf_model_state !== "invalid" ? "" : " needs-attention"}`}><span>{t(project.model_configuration_state === "ready" ? "projectsBasicReady" : "projectsBasicIncomplete")}</span><small>{t(`projectsPdfModel_${project.pdf_model_state}`)}</small></dd></div>
                </dl> : null}
                <footer className="project-card-footer">
                  <div className="project-card-status">
                    {archived ? <ToneBadge tone={archiveCleanupTone[project.archive_cleanup_status || "queued"]}>{t(`projectsArchiveCleanup_${project.archive_cleanup_status || "queued"}`)}</ToneBadge>
                      : project.derived_status ? <ToneBadge tone={derivedStatusTone[project.derived_status]}>{t(`projectsDerivedStatus_${project.derived_status}`)}</ToneBadge> : null}
                  </div>
                  <div className="project-card-actions">
                    {!archived && project.capabilities.can_archive_project ? <div className="project-card-menu" data-project-menu={project.id}>
                      <button aria-expanded={menuProjectId === project.id} aria-haspopup="menu" aria-label={format("projectsMoreActions", { name: project.name })} className="ws-icon-button" onClick={() => setMenuProjectId((current) => current === project.id ? null : project.id)} type="button"><MoreHorizontal aria-hidden="true" size={16} /></button>
                      {menuProjectId === project.id ? <div className="project-card-menu-list" role="menu">
                        <Link href={`/project/${project.id}/import`} role="menuitem"><ExternalLink aria-hidden="true" size={16} />{t("projectsOpenProject")}</Link>
                        <button className="project-archive-action" onClick={() => { setMenuProjectId(null); void openArchive(project); }} role="menuitem" type="button"><Archive aria-hidden="true" size={16} />{t("projectsArchiveMenuItem")}</button>
                      </div> : null}
                    </div> : null}
                    {!archived ? <Link className="action-button secondary project-enter-action" href={`/project/${project.id}/import`}>{t("projectsOpenProject")}<ArrowRight aria-hidden="true" size={16} /></Link> : null}
                    {archived && project.capabilities.can_retry_archive_cleanup && project.archive_cleanup_status === "failed" ? <button className="action-button secondary project-retry-action" disabled={retryingArchiveId === project.id} onClick={() => void retryArchiveCleanup(project)} type="button">{retryingArchiveId === project.id ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}{t("projectsArchiveCleanupRetry")}</button> : null}
                  </div>
                </footer>
              </article>
              );
            })}
          </div> : null}
        </section>
        {totalPages > 1 ? <Pagination buttonClassName="action-button secondary" canNext={!loading && page < totalPages} canPrevious={!loading && page > 1} className="project-pagination" iconSize={16} label={t("projectsPagination")} nextLabel={t("systemNextPage")} onNext={() => setPage((current) => Math.min(totalPages, current + 1))} onPrevious={() => setPage((current) => Math.max(1, current - 1))} previousLabel={t("systemPreviousPage")} summary={format("projectsPageSummary", { page, total: totalPages })} variant="text" /> : null}

        {isCreateOpen ? (
          <Modal onEscape={() => setIsCreateOpen(false)} aria-labelledby="create-project-title" className="modal-panel create-project-modal">
              <div className="modal-header"><div><p className="eyebrow">{t("knowledgeProjectLabel")}</p><h2 id="create-project-title">{t("projectsAddProject")}</h2></div><button aria-label={t("projectsCloseCreateProjectModal")} className="icon-button" onClick={() => setIsCreateOpen(false)} type="button"><X size={18} /></button></div>
              {nameInvalid ? <FeedbackMessage title={format("feedbackFieldSummary", { count: 1 })} actions={<button className="action-button secondary" onClick={() => nameInputRef.current?.focus()} type="button">{t("feedbackGoToField")}</button>} /> : null}
              {createError ? <FeedbackMessage tone="error"><strong>{errorMessage(createError)}</strong></FeedbackMessage> : null}
              {modelReadinessBlocked ? <div className="project-model-readiness" id="project-model-readiness" role="alert">
                {modelLoadState === "loading" ? <LoaderCircle aria-hidden="true" className="spin" size={20} /> : <AlertTriangle aria-hidden="true" size={20} />}
                <div>
                  <strong>{t("projectsModelReadinessTitle")}</strong>
                  {modelLoadState === "loading" ? <p>{t("projectsModelReadinessLoading")}</p> : null}
                  {modelLoadState === "error" ? <><p>{t("projectsModelReadinessLoadFailed")}</p>{modelLoadError ? <small>{errorMessage(modelLoadError)}</small> : null}</> : null}
                  {modelLoadState === "ready" && missingModelTypes.length ? <p>{format("projectsModelReadinessMissing", { models: missingModelList })}</p> : null}
                  {modelLoadState === "ready" && !missingModelTypes.length && !hasCompatibleModelPair ? <p>{t("projectsModelPairRequired")}</p> : null}
                  {modelLoadState !== "loading" ? <div className="project-model-readiness-actions">
                    {modelLoadState === "error" ? <button className="text-link" onClick={() => { void modelsRead.reload(); }} type="button"><RefreshCw size={16} />{t("projectsModelReadinessRetry")}</button> : null}
                    {canManageModels ? <Link className="text-link" href="/system?tab=models"><Settings size={16} />{t("projectsGoToAiModels")}</Link> : <span>{t("projectsContactAdministrator")}</span>}
                  </div> : null}
                </div>
              </div> : null}
              <div className="create-project-scroll">
	                <div className="create-project-grid">
	                  <section className="create-section"><div className="create-section-title"><FileText size={18} /><h3>{t("projectsBasicInfo")}</h3></div><div className="form-grid"><label><span id="project-name-label">{t("projectsName")} <span aria-hidden="true" className="project-create-required">*</span></span><input aria-labelledby="project-name-label" aria-describedby={nameInvalid ? "project-name-error" : undefined} aria-invalid={nameInvalid || undefined} name="project-name" onChange={event => { setName(event.target.value); if (event.target.value.trim()) setNameInvalid(false); }} placeholder={t("projectsNamePlaceholder")} ref={nameInputRef} required value={name} />{nameInvalid ? <FeedbackField id="project-name-error">{t("projectsNameRequired")}</FeedbackField> : null}</label><label className="wide">{t("systemDescription")}<textarea onChange={(event) => setDescription(event.target.value)} placeholder={t("projectsDescriptionPlaceholder")} value={description} /></label></div></section>
	                  <section className="create-section"><div className="create-section-title"><FileText size={18} /><h3>{t("projectsOcrModel")}</h3></div><div className="model-option-grid">{activeOcrModels.map((model) => <label className={model.id === ocrModelId ? "model-option selected" : "model-option"} key={model.id}><input checked={model.id === ocrModelId} name="ocr-model" onChange={() => setOcrModelId(model.id)} type="radio" /><strong>{model.name}</strong><small>{model.provider} · OCR · {modelStateLabel(model.is_active)}</small></label>)}{!activeOcrModels.length ? <p className="field-note">{t("projectsNoOcrModel")}</p> : null}</div></section>
	                  <section className="create-section"><div className="create-section-title"><BrainCircuit size={18} /><h3>{t("projectsLlmModel")}</h3></div><div className="model-option-grid">{activeChatModels.map((model) => <label className={model.id === llmModelId ? "model-option selected" : "model-option"} key={model.id}><input checked={model.id === llmModelId} name="llm-model" onChange={() => setLlmModelId(model.id)} type="radio" /><strong>{model.name}</strong><small>{model.provider} · {model.model_type} · {modelStateLabel(model.is_active)}</small></label>)}{!activeChatModels.length ? <p className="field-note">{t("projectsNoChatModel")}</p> : null}</div></section>
	                  <section className="create-section"><div className="create-section-title"><Workflow size={18} /><h3>{t("projectsEmbeddingModel")}</h3></div><p className="field-note">{selectedLlmModel ? t("projectsEmbeddingPairHelp") : t("projectsEmbeddingModelSelectLlmHelp")}</p><div className="model-option-grid">{pairedEmbeddingModels.map((model) => <label className={model.id === effectiveEmbeddingModelId ? "model-option selected" : "model-option"} key={model.id}><input checked={model.id === effectiveEmbeddingModelId} name="embedding-model" onChange={() => setEmbeddingModelId(model.id)} type="radio" /><strong>{model.name}</strong><small>{model.provider} · Embedding · {modelStateLabel(model.is_active)}</small></label>)}{!activeEmbeddingModels.length ? <p className="field-note">{t("projectsNoEmbeddingModel")}</p> : null}{activeEmbeddingModels.length && !pairedEmbeddingModels.length ? <p className="field-note">{t("projectsNoPairedEmbeddingModel")}</p> : null}</div></section>
	                  <section className="create-section"><div className="create-section-title"><Tags size={18} /><h3>{t("projectsTaggingModel")}</h3></div><p className="field-note">{t("projectsTaggingModelHelp")}</p><div className="model-option-grid">{activeTaggingModels.map((model) => <label className={model.id === taggingModelId ? "model-option selected" : "model-option"} key={model.id}><input checked={model.id === taggingModelId} name="tagging-model" onChange={() => setTaggingModelId(model.id)} type="radio" /><strong>{model.name}</strong><small>{model.provider} · {t("labelTagging")} · {modelStateLabel(model.is_active)}</small></label>)}{!activeTaggingModels.length ? <p className="field-note">{t("projectsNoTaggingModel")}</p> : null}</div></section>
	                </div>
              </div>
              {createDisabled && !readinessIsReason ? <p className="project-create-reason" id="project-create-disabled-reason" role={creating ? "status" : undefined}>{createDisabledDescription}</p> : null}
              <div className="modal-actions"><button className="action-button secondary" onClick={() => setIsCreateOpen(false)} type="button">{t("cancel")}</button><button aria-describedby={createReasonId} className="action-button" disabled={createDisabled} onClick={submitProject} type="button"><Plus size={16} /> {creating ? t("projectsCreating") : t("projectsCreateProject")}</button></div>
            </Modal>
        ) : null}

        {archiveTarget ? (
          <Modal onEscape={closeArchive} aria-labelledby="archive-project-title" className="modal-panel project-archive-modal">
              <div className="modal-header"><div className="modal-title-with-icon"><span className="danger-icon"><AlertTriangle size={20} /></span><div><h2 id="archive-project-title">{t("projectsArchiveTitle")}</h2><p>{archiveTarget.name}</p></div></div><button aria-label={t("close")} className="icon-button" disabled={archiving} onClick={closeArchive} type="button"><X size={18} /></button></div>
              {archiveError ? <FeedbackMessage tone="error"><strong>{errorMessage(archiveError)}</strong></FeedbackMessage> : null}
              {loadingArchiveImpact ? <div className="archive-impact-loading"><LoaderCircle className="spin" size={20} /> {t("loadingData")}</div> : null}
              {archiveImpact ? <>
                <FeedbackMessage tone="warning"><div><strong>{t("projectsArchivePermanentWarning")}</strong><p>{t("projectsArchivePermanentHelp")}</p></div></FeedbackMessage>
                <dl className="archive-impact-grid">
                  <div><dt>{t("projectsArchiveRetainedDocuments")}</dt><dd>{archiveImpact.completed_document_count}</dd></div>
                  <div><dt>{t("projectsArchiveRetainedVersions")}</dt><dd>{archiveImpact.completed_version_count}</dd></div>
                  <div><dt>{t("projectsArchiveDeletedVersions")}</dt><dd>{archiveImpact.unfinished_version_count}</dd></div>
                  <div><dt>{t("projectsArchiveDeletedDocuments")}</dt><dd>{archiveImpact.deleted_document_count}</dd></div>
                  <div><dt>{t("projectsArchiveDeletedFiles")}</dt><dd>{archiveImpact.unfinished_file_count}</dd></div>
                  <div><dt>{t("projectsArchiveDeletedWork")}</dt><dd>{archiveImpact.unfinished_pipeline_count + archiveImpact.unfinished_sync_count + archiveImpact.unfinished_validation_count + archiveImpact.unfinished_approval_count}</dd></div>
                  <div><dt>{t("projectsArchiveDeletedIndexes")}</dt><dd>{archiveImpact.unfinished_staging_index_count + archiveImpact.unfinished_embedding_build_count}</dd></div>
                  <div><dt>{t("projectsArchiveDeletedGraphs")}</dt><dd>{archiveImpact.unfinished_graph_count}</dd></div>
                </dl>
                <label className="archive-confirmation-field"><span>{format("projectsArchiveConfirmationLabel", { name: archiveTarget.name })}</span><input autoComplete="off" onChange={(event) => setArchiveConfirmation(event.target.value)} value={archiveConfirmation} /></label>
              </> : null}
              <div className="modal-actions"><button className="action-button secondary" disabled={archiving} onClick={closeArchive} type="button">{t("cancel")}</button><button className="action-button danger" disabled={!archiveImpact || archiveConfirmation !== archiveTarget.name || archiving} onClick={() => void confirmArchive()} type="button">{archiving ? <LoaderCircle className="spin" size={16} /> : <Archive size={16} />} {archiving ? t("projectsArchiving") : t("projectsArchiveConfirm")}</button></div>
            </Modal>
        ) : null}
      </>}
    </AppShell>
  );
}
