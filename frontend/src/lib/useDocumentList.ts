"use client";

import { useCallback, useMemo, useState, type SetStateAction } from "react";
import type { CreatedKnowledgeDocument as Document } from "../components/KnowledgeSourceModals";
import { documentListItems, receiveExtractionReceipt, receiveLiveRows, receivePipelineDocuments, receiveUploadDocuments, refreshDocumentList, uniqueDocuments, type DocumentList } from "./documentList";
import { mergeTerminalChunkCount } from "./terminalChunkCount";
import type { DocumentSummary } from "./api";

/** One atomic state prevents a refresh and an upload callback duplicating an ID. */
export function useDocumentList() {
  // `hidden`: documents added here that the search or filter in use did not return.
  const [state, setState] = useState<DocumentList & { hidden: ReadonlySet<string> }>({ live: [], created: [], hidden: new Set() });
  const setLiveDocuments = useCallback((action: SetStateAction<Document[]>) => {
    setState((current) => ({ ...current, live: uniqueDocuments(typeof action === "function" ? action(current.live) : action) }));
  }, []);
  const setCreatedImports = useCallback((action: SetStateAction<Document[]>) => {
    setState((current) => ({ ...current, created: uniqueDocuments(typeof action === "function" ? action(current.created) : action) }));
  }, []);
  const replaceLiveDocuments = useCallback((documents: Document[], filtered = false) => {
    setState((current) => {
      const next = refreshDocumentList(current, documents);
      return { ...next, hidden: new Set(filtered ? next.created.map((document) => document.id) : []) };
    });
  }, []);
  const receiveLiveDocuments = useCallback((documents: Document[], place: "start" | "end") => {
    setState((current) => ({ ...current, ...receiveLiveRows(current, documents, place) }));
  }, []);
  const updateUploadedDocumentSnapshots = useCallback((documents: Document[]) => {
    setState((current) => ({ ...current, ...receiveUploadDocuments(current, documents) }));
  }, []);
  const acceptExtractionReceipt = useCallback((expected: Document, receipt: Document) => {
    setState((current) => ({ ...current, ...receiveExtractionReceipt(current, expected, receipt) }));
  }, []);
  const updatePipelineSnapshots = useCallback((documents: Document[]) => {
    setState((current) => ({ ...current, ...receivePipelineDocuments(current, documents) }));
  }, []);
  const updateTerminalChunkCount = useCallback((expected: Document, summary: DocumentSummary) => {
    setState((state) => ({ ...state, live: state.live.map((item) => mergeTerminalChunkCount(item, expected, summary)),
      created: state.created.map((item) => mergeTerminalChunkCount(item, expected, summary)) }));
  }, []);
  const allDocuments = useMemo(() => documentListItems(state), [state]);
  const visibleDocuments = useMemo(() => {
    if (!state.hidden.size) return allDocuments;
    const listed = new Set(state.live.map((document) => document.id));
    return allDocuments.filter((document) => listed.has(document.id) || !state.hidden.has(document.id));
  }, [allDocuments, state]);
  return { liveDocuments: state.live, createdImports: state.created, allDocuments, visibleDocuments,
    setLiveDocuments, setCreatedImports, replaceLiveDocuments, receiveLiveDocuments, updateUploadedDocumentSnapshots, acceptExtractionReceipt, updatePipelineSnapshots, updateTerminalChunkCount };
}
