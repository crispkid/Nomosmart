"use client";

import { scrollChatToEnd } from "@/lib/scrollChatToEnd";
import { saveBlobAs, saveCsvFile } from "@/lib/download";
import { Modal } from "@/components/Modal";


import { UiValidationError } from "@/lib/transportError";
import { FeedbackMessage, FeedbackField } from "@/components/FeedbackMessage";
import { ChangeEvent, DragEvent, FormEvent, KeyboardEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Bot, Download, ListChecks, MessageSquarePlus, Send, Trash2, Upload, X } from "lucide-react";
import { useParams } from "next/navigation";
import { useAuth } from "@/components/AuthProvider";
import { cancelProjectChatValidationRun, createProjectChatValidationRun, deleteProjectChatConversation, downloadProjectChatConversationCsv, getChatDocument, getProjectChatConversation, getProjectServingStatus, listProjectChatConversationPage, queryProjectChat, retryFailedProjectChatValidationItems, updateProjectChatFeedback, type ChatDocumentItem, type DocumentScope, type ProjectServingStatusResponse, type ValidationRunResponse } from "@/lib/api";
import { ChatRequestEpoch, chatConversationAccess, chatScopeRevoked } from "@/lib/chatConversationAccess";
import { chatModeKey, ChatModePicker } from "@/components/ChatModePicker";
import { recordTurnContext } from "@/components/ChatTurnContextNote";
import type { ConversationMode } from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";
import { askDraftFor, clearAskDraft } from "@/lib/askDraft";
import { ValidationHistoryDialog } from "@/components/validationHistory/ValidationHistoryDialog";
import { useChatHistorySearch } from "@/lib/useChatHistorySearch";
import { useReadResource } from "@/lib/useReadResource";
import { readValidationRunUpdate } from "@/lib/validationRunPolling";
import { operationalCodeMessage, operationalErrorMessage } from "@/lib/operationalMessages";

import { conversationFromHistory, isUuid, keepsValidationRunOnUpload, newConversationId, parseValidationQuestionsCsv, questionTooLong, retrievalErrorMessage, sameScopeIds, validationItemMessage, validationItemsByInput, type CsvValidationQuestion, type Entry, type Judgment, type ProjectConversation } from "./projectChat/projectChatModel";
import { ProjectChatBatchUploadDialog } from "./projectChat/ProjectChatBatchUploadDialog";
import { ProjectChatDocumentScope } from "./projectChat/ProjectChatDocumentScope";
import { ProjectChatEntryPair } from "./projectChat/ProjectChatEntryPair";
import { ProjectChatHistoryList } from "./projectChat/ProjectChatHistoryList";
import { ProjectChatServingStatus } from "./projectChat/ProjectChatServingStatus";
import { ChatRetrievalSettings, EMPTY_RETRIEVAL_OVERRIDE, parseRetrievalOverride, type RetrievalOverride } from "./projectChat/ChatRetrievalSettings";

export function ProjectChatTest({ fixedVersionId }: { fixedVersionId?: string }) {
  const params = useParams<{ id?: string }>();
  const { apiFetch, authReady, currentUser } = useAuth();
  const { t, format, localize, localizeKnown } = useI18n();
  const [documentSource, setDocumentSource] = useState<"loading" | "live" | "empty" | "error">("loading");
  const [servingStatus, setServingStatus] = useState<ProjectServingStatusResponse | null>(null);
  const readyCount = servingStatus?.ready_index_count ?? 0;
  // Live documents looked up by version id; null = not a live document any more.
  const [knownDocuments, setKnownDocuments] = useState<Record<string, ChatDocumentItem | null>>({});
  // CHG-624 LVLUI624-001: the page decides the scope: the whole project (no versions sent) or the pinned document.
  const draftScopeIds = useMemo(() => fixedVersionId !== undefined ? [fixedVersionId] : [], [fixedVersionId]);
  const [conversations, setConversations] = useState<ProjectConversation[]>([]);
  const [activeConversationId, setActiveConversationId] = useState<string | null>(null);
  const [draftMode, setDraftMode] = useState<ConversationMode>("single");
  // CHG-486 TOPKP486-003: per-question K / P (empty = system defaults).
  const [retrievalOverride, setRetrievalOverride] = useState<RetrievalOverride>(EMPTY_RETRIEVAL_OVERRIDE);
  const retrievalValues = parseRetrievalOverride(retrievalOverride);
  const [historyStatus, setHistoryStatus] = useState<"loading" | "ready" | "error">("loading");
  const [historyError, setHistoryError] = useState("");
  const [historyCursor, setHistoryCursor] = useState<string | null>(null);
  const [historyBusy, setHistoryBusy] = useState(false);
  const scopeEpoch = useRef(new ChatRequestEpoch());
  const selectionEpoch = useRef(new ChatRequestEpoch());
  const [question, setQuestion] = useState("");
  const [revisionEntryId, setRevisionEntryId] = useState<number | null>(null);
  const [revisionText, setRevisionText] = useState("");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadFileName, setUploadFileName] = useState("");
  const [uploadQuestions, setUploadQuestions] = useState<CsvValidationQuestion[]>([]);
  const [uploadError, setUploadError] = useState("");
  const [uploadDragging, setUploadDragging] = useState(false);
  const [batchCreating, setBatchCreating] = useState(false);
  const batchCreateInFlight = useRef(false);
  const [batchCompletedCount, setBatchCompletedCount] = useState<number | null>(null);
  const [activeValidationRun, setActiveValidationRun] = useState<ValidationRunResponse | null>(null);
  const [validationConversationId, setValidationConversationId] = useState<string | null>(null);
  const [servingExpanded, setServingExpanded] = useState(false);
  const [validationHistoryOpen, setValidationHistoryOpen] = useState(false);
  const [deleteTargetId, setDeleteTargetId] = useState<string | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const chatThreadRef = useRef<HTMLDivElement>(null);
  const activeConversation = activeConversationId ? conversations.find((conversation) => conversation.id === activeConversationId) ?? null : null;
  const access = chatConversationAccess(activeConversation?.history, currentUser?.user_id);
  // An empty scope asks the whole project and needs one ready document; a document needs its own version ready.
  const scopeReady = useCallback((ids: string[]) => ids.length === 0 ? readyCount > 0
    : ids.length === 1 && ids.every((id) => Boolean(knownDocuments[id]?.index_ready)), [knownDocuments, readyCount]);
  const fixedScopeReady = fixedVersionId === undefined || (isUuid(fixedVersionId) && scopeReady([fixedVersionId])
    && (!activeConversation || sameScopeIds(activeConversation.scopeIds, [fixedVersionId])));
  const canContinue = authReady && historyStatus === "ready" && fixedScopeReady && !activeConversation?.validationRunId && (!activeConversation?.persisted || access.canContinue);
  const otherConversation = Boolean(activeConversation?.persisted && !access.isMine);
  const authorName = (activeConversation?.persisted ? activeConversation.history?.created_by_display_name : currentUser?.display_name)?.trim() || t("chatAuthorNameMissing");
  const scopeIds = activeConversation?.scopeIds ?? draftScopeIds;
  const entries = activeConversation?.entries ?? [];
  const queryBusy = entries.some((entry) => entry.loading);
  const latestEntry = entries[entries.length - 1];
  const judgments = activeConversation?.judgments ?? {};
  // Older conversations may list several documents; those can only be read (LVLSCOPE624-002).
  const oldSelection = scopeIds.length > 1;
  const draftUsable = fixedVersionId !== undefined || readyCount > 0;
  const orderedConversations = [...conversations].sort((a, b) => b.updatedAt - a.updatedAt);
  const persistedConversationCount = conversations.filter((conversation) => conversation.persisted).length;
  const allScopeIdsFormal = scopeIds.every((id) => /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(id));
  const allScopeIdsEligible = scopeReady(scopeIds) && (activeConversation !== null || draftUsable);
  const validationRunning = activeValidationRun ? ["queued", "running"].includes(activeValidationRun.status) : false;
  const validationFinished = activeValidationRun ? ["completed", "partial_failed", "failed", "cancelled"].includes(activeValidationRun.status) : batchCompletedCount !== null;
  const canRetryFailedValidation = activeValidationRun ? ["partial_failed", "failed"].includes(activeValidationRun.status) && activeValidationRun.failed_count > 0 : false;
  const documentSourceLabel = documentSource === "live" ? t("projectChatSourceLive") : documentSource === "empty" ? t("projectChatSourceNoActiveManifest") : documentSource === "error" ? t("projectChatSourceUnavailable") : t("projectChatSourceLoading");
  const servingReadinessLabel = servingStatus?.readiness === "ready" ? t("projectChatServingReady") : servingStatus?.readiness === "partial" ? t("projectChatServingPartial") : servingStatus?.readiness === "empty" ? t("projectChatServingEmpty") : t("projectChatServingLoading");

  const discardRevokedScope = useCallback((error: unknown) => {
    if (!chatScopeRevoked(error)) return false;
    scopeEpoch.current.invalidate();
    selectionEpoch.current.invalidate();
    setConversations([]);
    setHistoryCursor(null);
    setHistoryBusy(false);
    setActiveConversationId(null);
    setActiveValidationRun(null);
    setValidationConversationId(null);
    setKnownDocuments({});
    setServingStatus(null);
    setQuestion("");
    setUploadOpen(false);
    setValidationHistoryOpen(false);
    setRevisionEntryId(null);
    setHistoryStatus("error");
    setHistoryError(operationalErrorMessage(error, t, format));
    return true;
  }, [format, t]);

  // OPT424-035: the conversation history, the reference documents with serving status, and a running
  // validation run are read resources. Results commit only while the scope epoch captured when the
  // read started is current; they feed the chat state that questions and uploads also update.
  const projectId = params?.id ?? null;
  const historyScope = useRef(0);
  const readHistory = useCallback((signal: AbortSignal) => listProjectChatConversationPage(apiFetch, projectId!, { signal }), [apiFetch, projectId]);
  useReadResource(readHistory, JSON.stringify([projectId, currentUser?.user_id ?? null, fixedVersionId ?? null]), Boolean(authReady && projectId), {
    onStart: () => {
      scopeEpoch.current.invalidate();
      selectionEpoch.current.invalidate();
      setKnownDocuments({});
      setServingStatus(null);
      setDocumentSource("loading");
      setConversations([]);
      setActiveConversationId(null);
      setActiveValidationRun(null);
      setValidationConversationId(null);
      setHistoryCursor(null);
      setHistoryBusy(false);
      // CHG-639 REASK639-001: a question brought from the report waits in a new conversation until the person sends it.
      setQuestion(askDraftFor(projectId));
      setUploadOpen(false);
      setValidationHistoryOpen(false);
      setRevisionEntryId(null);
      setDeleteTargetId(null);
      historyScope.current = scopeEpoch.current.capture();
      setHistoryStatus("loading");
      setHistoryError("");
    },
    onData: (page) => {
      if (!scopeEpoch.current.isCurrent(historyScope.current)) return;
      const history = page.items.filter((item) => fixedVersionId === undefined || sameScopeIds(item.selected_document_version_ids, [fixedVersionId]));
      setHistoryCursor(page.next_cursor);
      setHistoryStatus("ready");
      setHistoryError("");
      if (history.length) {
        const restored = history.map(conversationFromHistory);
        setConversations(restored);
        // A version-pinned entry starts a fresh own conversation, never a shared one.
        setActiveConversationId(fixedVersionId === undefined && !askDraftFor(projectId) ? restored[0].id : null);
      } else {
        setConversations([]);
        setActiveConversationId(null);
      }
      clearAskDraft();
    },
    onError: (error) => {
      if (!scopeEpoch.current.isCurrent(historyScope.current) || discardRevokedScope(error)) return;
      setConversations([]);
      setActiveConversationId(null);
      setHistoryStatus("error");
      setHistoryError(operationalErrorMessage(error, t, format, "projectChatHistoryLoadFailed"));
    },
  });

  const documentsScope = useRef(0);
  // CHG-621 CHATUI621-001: the status line reads the summary with 3 documents; a fixed version is looked up by itself.
  const readDocuments = useCallback((signal: AbortSignal) => Promise.all([
    getProjectServingStatus(apiFetch, projectId!, signal),
    fixedVersionId !== undefined && isUuid(fixedVersionId) ? getChatDocument(apiFetch, projectId!, fixedVersionId, signal) : Promise.resolve(null),
  ]), [apiFetch, projectId, fixedVersionId]);
  useReadResource(readDocuments, JSON.stringify([projectId, currentUser?.user_id ?? null, fixedVersionId ?? null]), Boolean(authReady && projectId), {
    onStart: () => { documentsScope.current = scopeEpoch.current.capture(); },
    onData: ([status, fixed]) => {
      if (!scopeEpoch.current.isCurrent(documentsScope.current)) return;
      setServingStatus(status);
      if (fixed && fixedVersionId !== undefined) {
        setKnownDocuments((current) => ({ ...current, [fixedVersionId]: fixed.items.find((item) => item.document_version_id === fixedVersionId) ?? null }));
      }
      setDocumentSource(status.ready_index_count > 0 ? "live" : "empty");
    },
    onError: (error) => {
      if (!scopeEpoch.current.isCurrent(documentsScope.current)) return;
      if (discardRevokedScope(error)) return;
      setServingStatus(null);
      setDocumentSource("error");
    },
  });

  // A document conversation restored from history names a version this page has not read yet: look it up.
  const unknownScopeId = scopeIds.length === 1 && !(scopeIds[0] in knownDocuments) && isUuid(scopeIds[0]) ? scopeIds[0] : null;
  useEffect(() => {
    if (!authReady || !projectId || !unknownScopeId) return;
    const controller = new AbortController();
    const scope = scopeEpoch.current.capture();
    getChatDocument(apiFetch, projectId, unknownScopeId, controller.signal)
      .then((page) => {
        if (scopeEpoch.current.isCurrent(scope)) setKnownDocuments((current) => ({ ...current, [unknownScopeId]: page.items[0] ?? null }));
      })
      .catch(() => undefined);  // an unknown version stays unknown: the scope is simply not ready
    return () => controller.abort();
  }, [apiFetch, authReady, projectId, unknownScopeId]);

  // CHG-638 HISTQUI638-001: search results stay apart from the conversations of this page until one is opened or deleted.
  const search = useChatHistorySearch({ apiFetch, projectId: projectId ?? "", enabled: Boolean(authReady && projectId) && historyStatus === "ready", scopeMode: "published", onError: discardRevokedScope });
  const listedConversations = search.active
    ? search.items.filter((item) => fixedVersionId === undefined || sameScopeIds(item.selected_document_version_ids, [fixedVersionId]))
      .map((item) => conversations.find((conversation) => conversation.id === item.id) ?? conversationFromHistory(item))
    : orderedConversations;
  function keepSearched(id: string | null) {
    const found = search.active ? listedConversations.find((conversation) => conversation.id === id) : undefined;
    if (found) setConversations((current) => current.some((conversation) => conversation.id === found.id) ? current : [...current, found]);
  }

  async function loadMoreHistory() {
    if (!params?.id || !historyCursor || historyBusy) return;
    const scope = scopeEpoch.current.capture();
    setHistoryBusy(true);
    try {
      const page = await listProjectChatConversationPage(apiFetch, params.id, { cursor: historyCursor });
      if (!scopeEpoch.current.isCurrent(scope)) return;
      setConversations((current) => {
        const byId = new Map(current.map((item) => [item.id, item]));
        for (const item of page.items) if (!byId.has(item.id) && (fixedVersionId === undefined || sameScopeIds(item.selected_document_version_ids, [fixedVersionId]))) byId.set(item.id, conversationFromHistory(item));
        return [...byId.values()];
      });
      setHistoryCursor(page.next_cursor);
    } catch (error) {
      if (scopeEpoch.current.isCurrent(scope) && discardRevokedScope(error)) return;
      if (scopeEpoch.current.isCurrent(scope)) setHistoryError(operationalErrorMessage(error, t, format));
    } finally {
      if (scopeEpoch.current.isCurrent(scope)) setHistoryBusy(false);
    }
  }

  useEffect(() => {
    if (!chatThreadRef.current || !entries.length) return;
    scrollChatToEnd(chatThreadRef.current);
  }, [
    activeConversationId,
    entries.length,
    latestEntry?.answer,
    latestEntry?.citations?.length,
    latestEntry?.error,
    latestEntry?.loading
  ]);

  const validationScope = useRef(0);
  const validationRunId = activeValidationRun?.id ?? null;
  // CHG-518 API518-001: polls the progress view and fetches only the items whose status changed.
  const lastValidationRun = useRef<ValidationRunResponse | null>(null);
  useEffect(() => { lastValidationRun.current = activeValidationRun; }, [activeValidationRun]);
  const readValidationRun = useCallback((signal: AbortSignal) => readValidationRunUpdate(apiFetch, projectId!, validationRunId!, lastValidationRun.current, signal), [apiFetch, projectId, validationRunId]);
  // Polled every 2.5 s while the run is queued or running; a failed read keeps polling as before.
  useReadResource(readValidationRun, validationRunId, Boolean(authReady && projectId && validationRunId && validationRunning), {
    poll: () => 2500,
    onStart: () => { validationScope.current = scopeEpoch.current.capture(); },
    onData: (run) => {
      if (!scopeEpoch.current.isCurrent(validationScope.current)) return;
      // CHG-520 VAL520-008: a poll that changed nothing returns the last read itself; nothing is rendered again.
      if (run === lastValidationRun.current) return;
      setActiveValidationRun(run);
      setBatchCompletedCount(run.completed_count + run.failed_count);
      const itemsByInput = validationItemsByInput(run.items);
      setConversations((current) => current.map((conversation) => conversation.id === validationConversationId ? {
        ...conversation,
        entries: conversation.entries.map((entry) => {
          if (!entry.validationItemId) return entry;
          const item = itemsByInput.get(entry.validationItemId);
          if (!item) return entry;
          return {
            ...entry,
            recordId: item.chat_record_id ?? entry.recordId,
            answer: validationItemMessage(item.status, item.answer, t),
            context: recordTurnContext(item),
            citations: item.citations,
            loading: ["pending", "running"].includes(item.status),
            error: item.status === "error" ? operationalCodeMessage(item.error_code, t, format, "projectChatRetrievalFailed") : undefined,
            status: item.answer ? "answered" as const : undefined
          };
        }),
        updatedAt: Date.now()
      } : conversation));
    },
    onError: (error) => {
      if (!scopeEpoch.current.isCurrent(validationScope.current) || discardRevokedScope(error)) return;
      // CHG-520 VAL520-008: the next read is a full read, so the entries marked below are always redrawn.
      lastValidationRun.current = null;
      setConversations((current) => current.map((conversation) => conversation.id === validationConversationId ? { ...conversation, entries: conversation.entries.map((entry) => entry.validationItemId ? { ...entry, loading: false, error: retrievalErrorMessage(error, t, format) } : entry), updatedAt: Date.now() } : conversation));
    },
  });

  function startScopedConversation() {
    if (!draftUsable || historyStatus !== "ready" || !fixedScopeReady) return;
    search.clear();
    const existingDraft = conversations.find((conversation) => !conversation.persisted && !conversation.entries.length && sameScopeIds(conversation.scopeIds, draftScopeIds));
    if (existingDraft) {
      activateConversation(existingDraft);
      return;
    }
    const now = Date.now();
    const conversation: ProjectConversation = { id: newConversationId(), scopeIds: [...draftScopeIds], entries: [], judgments: {}, createdAt: now, updatedAt: now, mode: draftMode };
    setConversations((current) => [conversation, ...current]);
    activateConversation(conversation);
  }

  function activateConversation(conversation: ProjectConversation) {
    if (fixedVersionId !== undefined && !sameScopeIds(conversation.scopeIds, [fixedVersionId])) return;
    selectionEpoch.current.invalidate();
    setRevisionEntryId(null);
    setRevisionText("");
    setUploadOpen(false);
    setUploadError("");
    setDeleteTargetId(null);
    setActiveConversationId(conversation.id);
    setQuestion("");
  }

  async function confirmDeleteConversation() {
    if (!deleteTargetId || deleteBusy) return;
    const target = conversations.find((conversation) => conversation.id === deleteTargetId);
    if (!target) {
      setDeleteTargetId(null);
      return;
    }
    if (target.persisted && !chatConversationAccess(target.history, currentUser?.user_id).canDelete) return;
    const scope = scopeEpoch.current.capture();
    const selection = selectionEpoch.current.capture();
    setDeleteBusy(true);
    setDeleteError("");
    try {
      if (params?.id && isUuid(target.id) && target.persisted) {
        await deleteProjectChatConversation(apiFetch, params.id, target.id);
      }
      if (!scopeEpoch.current.isCurrent(scope)) return;
      search.remove(target.id);
      const remaining = conversations.filter((conversation) => conversation.id !== target.id);
      setConversations((current) => current.filter((conversation) => conversation.id !== target.id));
      if (selectionEpoch.current.isCurrent(selection) && target.id === activeConversationId) {
        const nextActive = [...remaining].sort((a, b) => b.updatedAt - a.updatedAt)[0];
        if (nextActive) activateConversation(nextActive);
        else {
          selectionEpoch.current.invalidate();
          setActiveConversationId(null);
          setQuestion("");
        }
      }
      setDeleteTargetId(null);
    } catch (error) {
      if (scopeEpoch.current.isCurrent(scope) && discardRevokedScope(error)) return;
      if (scopeEpoch.current.isCurrent(scope) && selectionEpoch.current.isCurrent(selection)) setDeleteError(operationalErrorMessage(error, t, format, "projectChatDeleteFailed"));
    } finally {
      if (scopeEpoch.current.isCurrent(scope)) setDeleteBusy(false);
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!question.trim() || !allScopeIdsEligible || queryBusy || !canContinue) return;
    const scope = scopeEpoch.current.capture();
    const selection = selectionEpoch.current.capture();
    const now = Date.now();
    const text = question.trim();
    const localConversationId = activeConversation?.id ?? newConversationId();
    const localScopeIds = [...scopeIds];
    const localEntries = [...entries];
    // CHG-435: a multi-turn conversation continues from its latest saved answer.
    const localMode: ConversationMode = activeConversation?.mode ?? draftMode;
    const previousRecordId = localMode === "multi" ? ([...localEntries].reverse().find((entry) => entry.recordId && !entry.error)?.recordId ?? activeConversation?.history?.latest_record_id ?? undefined) : undefined;
    const pendingEntry: Entry = { id: now, question: text, loading: false };
    const liveEligible = Boolean(params?.id) && allScopeIdsEligible && allScopeIdsFormal;
    setConversations((current) => {
      if (current.some((conversation) => conversation.id === localConversationId)) {
        return current.map((conversation) => conversation.id === localConversationId ? { ...conversation, entries: [...conversation.entries, { ...pendingEntry, loading: liveEligible }], updatedAt: now } : conversation);
      }
      return [{ id: localConversationId, scopeIds: localScopeIds, entries: [{ ...pendingEntry, loading: liveEligible }], judgments: {}, createdAt: now, updatedAt: now, mode: localMode }, ...current];
    });
    setActiveConversationId(localConversationId);
    setQuestion("");
    if (!liveEligible) {
      setConversations((current) => current.map((conversation) => conversation.id === localConversationId ? {
        ...conversation,
        entries: conversation.entries.map((entry) => entry.id === now ? { ...entry, loading: false, error: t("projectChatLiveScopeRequired") } : entry),
        updatedAt: Date.now()
      } : conversation));
      return;
    }
    try {
      const result = await queryProjectChat(apiFetch, params.id!, { question: text, scope_mode: "published", document_version_ids: fixedVersionId !== undefined ? [fixedVersionId] : localScopeIds.length ? localScopeIds : undefined, conversation_id: isUuid(localConversationId) ? localConversationId : undefined, conversation_title: localEntries[0]?.question || text, conversation_mode: localMode, previous_record_id: previousRecordId, top_k: retrievalValues.top_k, top_p: retrievalValues.top_p }, (partial) => {
        if (!scopeEpoch.current.isCurrent(scope)) return;
        setConversations((current) => current.map((conversation) => conversation.id === localConversationId ? { ...conversation, entries: conversation.entries.map((entry) => entry.id === now ? { ...entry, answer: partial } : entry) } : conversation));
      });
      if (!scopeEpoch.current.isCurrent(scope)) return;
      setConversations((current) => current.map((conversation) => conversation.id === localConversationId ? { ...conversation, id: result.conversation_id || conversation.id, persisted: Boolean(result.conversation_id) || conversation.persisted, entries: conversation.entries.map((entry) => entry.id === now ? { ...entry, recordId: result.chat_record_id ?? undefined, answer: result.answer, citations: result.citations, status: result.status, retrievalStrategy: result.retrieval_strategy, context: result.context, loading: false } : entry), updatedAt: Date.now() } : conversation));
      setHistoryStatus("ready");
      setHistoryError("");
      if (result.conversation_id) {
        setActiveConversationId((current) => current === localConversationId ? result.conversation_id! : current);
        const saved = await getProjectChatConversation(apiFetch, params.id!, result.conversation_id);
        if (!scopeEpoch.current.isCurrent(scope)) return;
        setConversations((current) => current.map((conversation) => conversation.id === saved.id ? conversationFromHistory(saved) : conversation));
      }
    } catch (error) {
      if (!scopeEpoch.current.isCurrent(scope)) return;
      if (discardRevokedScope(error)) return;
      setConversations((current) => current.map((conversation) => conversation.id === localConversationId ? { ...conversation, entries: conversation.entries.map((entry) => entry.id === now ? { ...entry, loading: false, error: retrievalErrorMessage(error, t, format) } : entry), updatedAt: Date.now() } : conversation));
      // A question that is too long can only be asked again once it is shortened.
      if (questionTooLong(error) && selectionEpoch.current.isCurrent(selection)) setQuestion(text);
    }
  }

  function submitOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    event.currentTarget.form?.requestSubmit();
  }

  function openUploadModal() {
    if (!canContinue) return;
    setUploadFileName("");
    setUploadQuestions([]);
    setUploadError("");
    setUploadDragging(false);
    // CHG-520 VAL520-003: a queued or running run stays active, so cancelling the dialog does not stop its polling.
    if (!keepsValidationRunOnUpload(activeValidationRun?.status)) {
      setBatchCompletedCount(null);
      setActiveValidationRun(null);
    }
    setUploadOpen(true);
  }

  async function processUploadFile(file?: File) {
    const scope = scopeEpoch.current.capture();
    const selection = selectionEpoch.current.capture();
    setUploadQuestions([]);
    setUploadError("");
    setBatchCompletedCount(null);
    if (!file) return;
    setUploadFileName(file.name);
    if (!file.name.toLowerCase().endsWith(".csv")) {
      setUploadError(t("projectChatCsvOnly"));
      return;
    }
    try {
      const contents = await file.text();
      if (!scopeEpoch.current.isCurrent(scope) || !selectionEpoch.current.isCurrent(selection)) return;
      const questions = parseValidationQuestionsCsv(contents, scopeIds, format);
      setUploadQuestions(questions);
    } catch (error) {
      if (!scopeEpoch.current.isCurrent(scope) || !selectionEpoch.current.isCurrent(selection)) return;
      setUploadError(error instanceof UiValidationError ? t(error.key) : error instanceof Error && !(`status` in error) ? localizeKnown(error.message) ?? t("projectChatCsvParseFailed") : operationalErrorMessage(error, t, format, "projectChatCsvParseFailed"));
    }
  }

  async function selectUploadFile(event: ChangeEvent<HTMLInputElement>) {
    await processUploadFile(event.target.files?.[0]);
    event.target.value = "";
  }

  function dropUploadFile(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    setUploadDragging(false);
    void processUploadFile(event.dataTransfer.files?.[0]);
  }

  function downloadQuestionTemplate() {
    const template = "\uFEFFquestion,expected_answer,expected_keywords,category,priority,conversation_key,turn\n"
      + `"${t("projectChatTemplateQuestion")}","${t("projectChatTemplateExpectedAnswer")}","${t("projectChatTemplateKeywords")}","${t("projectChatTemplateCategory")}","${t("projectChatTemplatePriority")}","",""\n`;
    saveCsvFile(template, "nomosmart-project-chat-test-template.csv");
  }

  async function confirmBatchUpload() {
    // CHG-520 VAL520-006: an invalid K / P stops the upload instead of silently using the project defaults.
    if (!uploadQuestions.length || uploadError || queryBusy || !canContinue || retrievalValues.invalid || batchCreateInFlight.current) return;
    const scope = scopeEpoch.current.capture();
    const selection = selectionEpoch.current.capture();
    const started = Date.now();
    const localConversationId = newConversationId();
    const localScopeIds = [...scopeIds];
    if (params?.id && allScopeIdsFormal && allScopeIdsEligible) {
      batchCreateInFlight.current = true;
      setBatchCreating(true);
      try {
        const run = await createProjectChatValidationRun(apiFetch, params.id, { uploaded_file_name: uploadFileName || null, scope_mode: "published", selected_document_version_ids: localScopeIds.length ? localScopeIds : null, questions: uploadQuestions, retrieval_top_k: retrievalValues.top_k, retrieval_top_p: retrievalValues.top_p });
        if (!scopeEpoch.current.isCurrent(scope)) return;
        setActiveValidationRun(run);
        setValidationConversationId(localConversationId);
        const validationEntries: Entry[] = run.items.map((item, index) => ({ id: started + index, validationItemId: item.input_item_id, question: item.conversation_key ? `${format("validationScenarioTurnLabel", { key: item.conversation_key, turn: item.turn ?? 0 })}｜${item.question}` : item.question, context: recordTurnContext(item), answer: validationItemMessage(item.status, item.answer, t), citations: item.citations, loading: ["pending", "running"].includes(item.status), error: item.status === "error" ? operationalCodeMessage(item.error_code, t, format, "projectChatRetrievalFailed") : undefined, status: item.answer ? "answered" as const : undefined }));
        setConversations((current) => {
          if (current.some((conversation) => conversation.id === localConversationId)) {
            return current.map((conversation) => conversation.id === localConversationId ? { ...conversation, entries: [...conversation.entries, ...validationEntries], updatedAt: started } : conversation);
          }
          return [{ id: localConversationId, scopeIds: localScopeIds, entries: validationEntries, judgments: {}, createdAt: started, updatedAt: started, validationRunId: run.id, mode: "single" }, ...current];
        });
        if (selectionEpoch.current.isCurrent(selection)) setActiveConversationId(localConversationId);
        setHistoryStatus("ready");
        setHistoryError("");
        setBatchCompletedCount(run.completed_count + run.failed_count);
        return;
      } catch (error) {
        if (!scopeEpoch.current.isCurrent(scope) || !selectionEpoch.current.isCurrent(selection)) return;
        if (discardRevokedScope(error)) return;
        setUploadError(retrievalErrorMessage(error, t, format));
        return;
      } finally {
        batchCreateInFlight.current = false;
        setBatchCreating(false);
      }
    }
    setUploadError(t("projectChatBatchLiveScopeRequired"));
  }

  async function retryFailedValidationItems() {
    if (!params?.id || !activeValidationRun || otherConversation || activeConversationId !== validationConversationId) return;
    const scope = scopeEpoch.current.capture();
    try {
      const run = await retryFailedProjectChatValidationItems(apiFetch, params.id, activeValidationRun.id);
      if (!scopeEpoch.current.isCurrent(scope)) return;
      setActiveValidationRun(run);
      setBatchCompletedCount(run.completed_count + run.failed_count);
      const itemsByInput = validationItemsByInput(run.items);  // CHG-520 VAL520-001: retried items have new ids
      setConversations((current) => current.map((conversation) => conversation.id === validationConversationId ? { ...conversation, entries: conversation.entries.map((entry) => {
        const item = entry.validationItemId ? itemsByInput.get(entry.validationItemId) : undefined;
        return item && ["pending", "running"].includes(item.status) ? { ...entry, answer: t("projectChatRetryQueued"), loading: true, error: undefined } : entry;
      }) } : conversation));
    } catch (error) {
      if (scopeEpoch.current.isCurrent(scope) && discardRevokedScope(error)) return;
      if (scopeEpoch.current.isCurrent(scope)) setUploadError(retrievalErrorMessage(error, t, format));
    }
  }

  async function stopValidationRun() {
    if (!params?.id || !activeValidationRun) return;
    const scope = scopeEpoch.current.capture();
    try {
      await cancelProjectChatValidationRun(apiFetch, params.id, activeValidationRun.id);
      // The next poll reads the stopped batch and its cancelled questions.
    } catch (error) {
      if (!scopeEpoch.current.isCurrent(scope) || discardRevokedScope(error)) return;
      setUploadError(retrievalErrorMessage(error, t, format));
    }
  }

  async function persistFeedback(entry: Entry, evaluation: Judgment) {
    const next = evaluation === "revision" ? "needs_revision" : "correct";
    if (!params?.id || !entry.recordId || !access.canEvaluate || !activeConversationId) return;
    const scope = scopeEpoch.current.capture();
    const selection = selectionEpoch.current.capture();
    const conversationId = activeConversationId;
    try {
      const updated = await updateProjectChatFeedback(apiFetch, params.id, entry.recordId, { evaluation: next, revision_suggestion: next === "needs_revision" ? revisionText : null });
      if (!scopeEpoch.current.isCurrent(scope)) return;
      setConversations((current) => current.map((item) => item.id === conversationId ? { ...item,
        judgments: { ...item.judgments, [entry.id]: evaluation },
        entries: item.entries.map((known) => known.id === entry.id ? { ...known, revisionSuggestion: updated.revision_suggestion } : known),
        history: item.history ? { ...item.history, records: item.history.records.map((record) => record.id === updated.id ? updated : record) } : undefined,
      } : item));
      if (selectionEpoch.current.isCurrent(selection)) setRevisionEntryId(null);
    } catch (error) {
      if (scopeEpoch.current.isCurrent(scope) && discardRevokedScope(error)) return;
      if (scopeEpoch.current.isCurrent(scope) && selectionEpoch.current.isCurrent(selection)) setHistoryError(operationalErrorMessage(error, t, format));
    }
  }

  async function downloadConversation() {
    if (!params?.id || !activeConversation?.persisted || !isUuid(activeConversation.id) || !access.canExport) return;
    const scope = scopeEpoch.current.capture();
    const selection = selectionEpoch.current.capture();
    try {
      const blob = await downloadProjectChatConversationCsv(apiFetch, params.id, activeConversation.id, { scope_mode: "published" });
      if (!scopeEpoch.current.isCurrent(scope) || !selectionEpoch.current.isCurrent(selection)) return;
      saveBlobAs(blob, `nomosmart-project-chat-${activeConversation.id}.csv`);
    } catch (error) {
      if (!scopeEpoch.current.isCurrent(scope) || !selectionEpoch.current.isCurrent(selection) || discardRevokedScope(error)) return;
      setHistoryError(retrievalErrorMessage(error, t, format));
    }
  }

  return (
    <>
    {fixedVersionId !== undefined ? <p className={fixedScopeReady ? "feature-summary" : "field-error"} role={fixedScopeReady ? "status" : "alert"}>
      {t(fixedScopeReady ? "projectChatFixedScopeHelp" : "projectChatFixedScopeUnavailable")}
    </p> : null}
    <section className="project-chat-shell">
      <aside className="project-chat-sidebar">
        <ProjectChatDocumentScope readyCount={readyCount} scopeDocument={scopeIds.length === 1 ? knownDocuments[scopeIds[0]] : undefined} scopeIds={scopeIds} sourceLabel={documentSourceLabel} statusRead={servingStatus !== null} />
        <ProjectChatServingStatus servingExpanded={servingExpanded} servingReadinessLabel={servingReadinessLabel} servingStatus={servingStatus} setServingExpanded={setServingExpanded} />
        <div aria-hidden="true" className="project-sidebar-divider" role="separator" />
        <ProjectChatHistoryList activateConversation={(conversation) => { keepSearched(conversation.id); activateConversation(conversation); }} activeConversationId={activeConversationId} currentUser={currentUser} historyBusy={historyBusy} historyCursor={historyCursor} historyError={historyError} historyStatus={historyStatus} loadMoreHistory={loadMoreHistory} orderedConversations={listedConversations} persistedConversationCount={persistedConversationCount} search={search} setDeleteError={setDeleteError} setDeleteTargetId={(id) => { keepSearched(id); setDeleteTargetId(id); }} />
        <dl className="project-chat-models"><div><dt>LLM</dt><dd>{t("projectChatModelConfigured")}</dd></div><div><dt>Embedding</dt><dd>{t("projectChatModelConfigured")}</dd></div><div><dt>{t("labelIndex")}</dt><dd>{t("projectChatProductionActiveOnly")}</dd></div></dl>
      </aside>

      <div className="chat-conversation-panel project-chat-main">
        <header className="chat-conversation-header">
          <div><strong>{t("projectChatKnowledgeValidation")}</strong><small>{t(chatModeKey(activeConversation?.mode ?? draftMode))} · {scopeIds.length ? format("projectChatCurrentScopeSummary", { count: scopeIds.length }) : t("projectChatCurrentScopeAll")}</small></div>
          <div className="chat-conversation-header-actions">
            <button className="action-button secondary" disabled={!allScopeIdsEligible || queryBusy || !canContinue} onClick={openUploadModal} type="button"><Upload size={16} /> {t("uploadTestConversations")}</button>
            <button className="action-button secondary" disabled={!authReady || !projectId} onClick={() => setValidationHistoryOpen(true)} type="button"><ListChecks size={16} /> {t("validationHistory")}</button>
            <button className="action-button secondary" disabled={!entries.length || !access.canExport} onClick={() => void downloadConversation()} type="button"><Download size={16} /> {t("downloadConversation")}</button>
            <button className="action-button secondary" disabled={!draftUsable || historyStatus !== "ready"} onClick={startScopedConversation} type="button"><MessageSquarePlus size={16} /> {t("chatNewOwnConversation")}</button>
          </div>
        </header>
        <div className="chat-thread" aria-live="polite" ref={chatThreadRef}>
          {historyStatus === "ready" && historyError ? <FeedbackField>{localize(historyError)}</FeedbackField> : null}
          {(activeConversation?.persisted || activeConversation?.validationRunId) && !canContinue ? <FeedbackMessage tone="info">{t(otherConversation ? "chatOtherConversationReadOnly" : oldSelection ? "projectChatOldScopeReadOnly" : "chatConversationWriteDenied")}</FeedbackMessage> : null}
          {!entries.length ? <div className="chat-empty-state"><Bot size={24} /><strong>{t("projectChatEmptyTitle")}</strong><span>{t("projectChatEmptyHelp")}</span></div> : null}
          {entries.map((entry) => <ProjectChatEntryPair access={access} authorName={authorName} entry={entry} judgments={judgments} key={entry.id} persistFeedback={persistFeedback} setRevisionEntryId={setRevisionEntryId} setRevisionText={setRevisionText} />)}
        </div>
        <ChatModePicker locked={Boolean(activeConversation && (activeConversation.entries.length || activeConversation.persisted))} mode={activeConversation?.mode ?? draftMode} onChange={(mode) => {
          setDraftMode(mode);
          if (activeConversation && !activeConversation.entries.length && !activeConversation.persisted) setConversations((current) => current.map((conversation) => conversation.id === activeConversation.id ? { ...conversation, mode } : conversation));
        }} />
        {params?.id ? <ChatRetrievalSettings apiFetch={apiFetch} projectId={params.id} value={retrievalOverride} onChange={setRetrievalOverride} disabled={queryBusy} t={t} format={format} /> : null}
        <form aria-busy={queryBusy} className="chat-composer" onSubmit={submit}><label htmlFor="project-chat-question">{t("askQuestion")}</label><div><textarea disabled={!canContinue || queryBusy} id="project-chat-question" onChange={(event) => setQuestion(event.target.value)} onKeyDown={submitOnEnter} placeholder={t("projectChatQuestionPlaceholder")} rows={2} value={question} /><button aria-label={queryBusy ? t("chatWaitingForAnswer") : t("sendQuestion")} className="action-button" disabled={!canContinue || !question.trim() || !allScopeIdsEligible || queryBusy || retrievalValues.invalid} type="submit"><Send size={16} /> {queryBusy ? t("chatWaitingForAnswer") : t("sendQuestion")}</button></div></form>
      </div>
    </section>
    {uploadOpen ? <ProjectChatBatchUploadDialog activeValidationRun={activeValidationRun} batchCompletedCount={batchCompletedCount} canRetryFailedValidation={canRetryFailedValidation} confirmBatchUpload={confirmBatchUpload} creating={batchCreating} downloadQuestionTemplate={downloadQuestionTemplate} dropUploadFile={dropUploadFile} retrievalInvalid={retrievalValues.invalid} retryFailedValidationItems={retryFailedValidationItems} scopeIds={scopeIds} selectUploadFile={selectUploadFile} stopValidationRun={stopValidationRun} setUploadDragging={setUploadDragging} setUploadOpen={setUploadOpen} uploadDragging={uploadDragging} uploadError={uploadError} uploadFileName={uploadFileName} uploadQuestions={uploadQuestions} validationFinished={validationFinished} /> : null}
    {validationHistoryOpen && projectId ? <ValidationHistoryDialog apiFetch={apiFetch} canRun={draftUsable && fixedScopeReady} onClose={() => setValidationHistoryOpen(false)} onError={discardRevokedScope} projectId={projectId} /> : null}
    {revisionEntryId !== null ? <Modal onEscape={() => setRevisionEntryId(null)} aria-labelledby="project-chat-revision-title" className="modal-panel chat-small-modal"><div className="modal-header"><div><p className="eyebrow">{t("answerNeedsRevision")}</p><h2 id="project-chat-revision-title">{t("revisionSuggestion")}</h2></div><button aria-label={t("close")} className="icon-button" onClick={() => setRevisionEntryId(null)} type="button"><X size={18} /></button></div><form className="revision-suggestion-form" onSubmit={(event) => { event.preventDefault(); if (!revisionText.trim() || !access.canEvaluate) return; const target = entries.find((entry) => entry.id === revisionEntryId); if (target) void persistFeedback(target, "revision"); }}><textarea aria-label={t("revisionSuggestion")} onChange={(event) => setRevisionText(event.target.value)} placeholder={t("revisionPlaceholder")} required value={revisionText} /><div className="modal-actions"><button className="action-button secondary" onClick={() => setRevisionEntryId(null)} type="button">{t("cancel")}</button><button className="action-button" disabled={!revisionText.trim()} type="submit">{t("saveSuggestion")}</button></div></form></Modal> : null}
    {deleteTargetId ? <Modal onEscape={() => { if (!deleteBusy) setDeleteTargetId(null); }} aria-labelledby="project-chat-delete-title" className="modal-panel chat-small-modal"><div className="modal-header"><div><p className="eyebrow">{t("projectChatDeleteConversationEyebrow")}</p><h2 id="project-chat-delete-title">{t("projectChatDeleteConversationTitle")}</h2></div><button aria-label={t("close")} className="icon-button" disabled={deleteBusy} onClick={() => setDeleteTargetId(null)} type="button"><X size={18} /></button></div><div className="delete-confirmation-body"><Trash2 size={20} /><p>{t("projectChatDeleteConversationHelp")}</p>{deleteError ? <FeedbackField>{localize(deleteError)}</FeedbackField> : null}</div><div className="modal-actions"><button className="action-button secondary" disabled={deleteBusy} onClick={() => setDeleteTargetId(null)} type="button">{t("cancel")}</button><button className="action-button danger" disabled={deleteBusy} onClick={() => { void confirmDeleteConversation(); }} type="button"><Trash2 size={16} /> {deleteBusy ? t("projectChatDeletingConversation") : t("projectChatConfirmDeleteConversation")}</button></div></Modal> : null}
    </>
  );
}
