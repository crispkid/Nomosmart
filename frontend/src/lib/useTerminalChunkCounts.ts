"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { CreatedKnowledgeDocument as Document } from "../components/KnowledgeSourceModals";
import { readProjectDocuments, type ApiFetch, type DocumentSummary } from "./api";
import { extractionRunKey } from "./manualExtraction";
import { needsTerminalChunkCount, terminalCountScopeMatches, TerminalCountAttempts } from "./terminalChunkCount";

type Options = { projectId: string; enabled: boolean; documents: Document[]; apiFetch: ApiFetch;
  receive: (expected: Document, summary: DocumentSummary) => void };
/** One read of the documents that finished together; those finishing after it was sent get a read of their own. */
type Read = { controller: AbortController; promise: Promise<DocumentSummary[]>; targets: Map<string, Document>; sent: boolean };

function abortAll(reads: Set<Read>) {
  for (const read of reads) read.controller.abort();
  reads.clear();
}

export function useTerminalChunkCounts(options: Options) {
  const current = useRef(options);
  const attempts = useRef(new TerminalCountAttempts());
  const mounted = useRef(false);
  const reads = useRef(new Set<Read>());
  const [states, setStates] = useState<Record<string, "pending" | "failed">>({});

  useEffect(() => { current.current = options; }, [options]);
  const request = useCallback((expected: Document, manual = false) => {
    const scope = current.current;
    const key = extractionRunKey(scope.projectId, expected);
    if (!scope.enabled || !key || !needsTerminalChunkCount(expected) || !attempts.current.begin(key, manual)) return;
    setStates((state) => ({ ...state, [key]: "pending" }));
    let open = [...reads.current].find((item) => !item.sent);
    if (!open) {
      const created: Read = { controller: new AbortController(), targets: new Map(), sent: false, promise: Promise.resolve().then(() => {
        created.sent = true;
        const ids = [...created.targets.values()].map((target) => target.id);
        return readProjectDocuments(scope.apiFetch, scope.projectId, ids, created.controller.signal);
      }) };
      reads.current.add(created);
      open = created;
    }
    const work = open;
    work.targets.set(key, expected);
    void work.promise.then((summaries) => {
      if (work.controller.signal.aborted || !work.targets.has(key) || !current.current.enabled
        || current.current.projectId !== scope.projectId
        || !current.current.documents.some((item) => terminalCountScopeMatches(item, expected))) return;
      const summary = summaries.find((item) => item.id === expected.id);
      if (summary) current.current.receive(expected, summary);
    }).catch(() => {
      // Existing terminal/progress remains truthful; only the count is unknown.
    }).finally(() => {
      attempts.current.finish(key);
      reads.current.delete(work);
      // A successful scoped merge hides this fallback. Missing/mismatched/null
      // summaries show a retry, rather than turning an initial zero into truth.
      if (mounted.current) setStates((state) => ({ ...state, [key]: "failed" }));
    });
  }, []);

  useEffect(() => {
    if (!options.enabled) {
      abortAll(reads.current);
      return;
    }
    for (const work of reads.current) {
      for (const [key, expected] of work.targets) {
        if (!options.documents.some((item) => terminalCountScopeMatches(item, expected))) work.targets.delete(key);
      }
      if (!work.targets.size) { work.controller.abort(); reads.current.delete(work); }
    }
    for (const document of options.documents) request(document);
  }, [options, request]);
  useEffect(() => {
    mounted.current = true;
    const pending = reads.current;
    return () => { mounted.current = false; abortAll(pending); };
  }, []);

  return { retry: (document: Document) => request(document, true), state: (document: Document) => {
    if (!needsTerminalChunkCount(document)) return "known" as const;
    return states[extractionRunKey(options.projectId, document)!] ?? "pending";
  } };
}
