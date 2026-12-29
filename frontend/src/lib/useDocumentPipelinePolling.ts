"use client";

import { useEffect, useRef } from "react";
import type { CreatedKnowledgeDocument as Document } from "../components/KnowledgeSourceModals";
import { getPipelineDetails, type ApiFetch, type PipelineRunDetail } from "./api";
import { fileProcessingPollDelay, isPollingAuthorizationFailure } from "./fileProcessingPolling";
import { ReadResource } from "./readResource";
import { extractionRunKey, fileObservationMode, type PipelineObservationOwnership } from "./manualExtraction";
import { receiveUploadDocuments } from "./documentList";

type Options = {
  projectId: string;
  enabled: boolean;
  documents: Document[];
  apiFetch: ApiFetch;
  applyDetail: (document: Document, detail: PipelineRunDetail) => Document;
  receive: (documents: Document[]) => void;
  ownership: PipelineObservationOwnership;
};
type Observer = {
  key: string; projectId: string; document: Document;
  release: () => void; active: () => boolean;
  /** Its polling settings are unusable or it is no longer in the project, so it is not read again. */
  stopped: boolean;
};

/**
 * List-owned, GET-only observation. The upload modal owns observation while open.
 * All observed runs share one request per round (CHG-635 PIPEBATCH635-002); the shortest interval among them
 * decides when the next round starts. Each run keeps its own ownership lease, cleanup budget and stop rules.
 */
export function useDocumentPipelinePolling(options: Options) {
  const current = useRef(options);
  const observers = useRef(new Map<string, Observer>());
  const denied = useRef(new Set<string>());
  const round = useRef<ReturnType<typeof createRound> | null>(null);

  useEffect(() => {
    current.current = options;
    const active = new Map(options.enabled ? options.documents.flatMap((document) => {
      const key = extractionRunKey(options.projectId, document);
      return key && fileObservationMode(document) ? [[key, document] as const] : [];
    }) : []);
    for (const [key, observer] of observers.current) {
      const next = active.get(key);
      if (!next || !observer.active()) { observer.release(); observers.current.delete(key); }
      else observer.document = next;
    }
    for (const [key, document] of active) {
      if (observers.current.has(key) || denied.current.has(key)) continue;
      const lease = options.ownership.acquire(key, "list");
      if (fileObservationMode(document) === "cleanup" && options.ownership.cleanupBudget.exhausted(key)) {
        options.receive([cleanupStopped(document)]);
        lease.release();
        continue;
      }
      observers.current.set(key, { key, projectId: options.projectId, document, release: lease.release, active: lease.active, stopped: false });
    }
    round.current ??= createRound(current, observers.current, denied.current);
    round.current.arrange();
  }, [options]);

  useEffect(() => {
    const entries = observers.current;
    const blocked = denied.current;
    const visibility = () => round.current?.arrange();
    globalThis.document.addEventListener("visibilitychange", visibility);
    return () => {
      globalThis.document.removeEventListener("visibilitychange", visibility);
      round.current?.dispose();
      round.current = null;
      for (const observer of entries.values()) observer.release();
      entries.clear();
      blocked.clear();
    };
  }, []);
}

function cleanupStopped(document: Document): Document {
  return { ...document, pipeline: { ...document.pipeline, observationInterrupted: true, cleanupObservationStopped: true } };
}

/** One read for every observed run at a time, and the timer of the next one. */
function createRound(current: { current: Options }, observers: Map<string, Observer>, denied: Set<string>) {
  let reading: Observer[] | null = null;
  let last: number | null = null;

  const budget = () => current.current.ownership.cleanupBudget;
  const mode = (observer: Observer) => fileObservationMode(observer.document);
  const valid = (observer: Observer) => observers.get(observer.key) === observer && observer.active() && !observer.stopped
    && current.current.enabled && !denied.has(observer.key) && Boolean(mode(observer))
    && current.current.documents.some((item) => extractionRunKey(current.current.projectId, item) === observer.key
      && Boolean(fileObservationMode(item)));
  const fail = (observer: Observer, error: unknown): Document | null => {
    if (!valid(observer)) return null;
    const invalidContract = error instanceof Error && error.message === "file_processing_poll_contract_invalid";
    const refused = isPollingAuthorizationFailure(error);
    const stopped = mode(observer) === "cleanup" && (budget().exhausted(observer.key) || invalidContract || refused);
    if (refused) denied.add(observer.key);
    if (invalidContract) observer.stopped = true;
    observer.document = { ...observer.document, pipeline: { ...observer.document.pipeline, observationInterrupted: true, cleanupObservationStopped: stopped } };
    return observer.document;
  };
  const accept = (observer: Observer, detail: PipelineRunDetail | undefined): Document | null => {
    if (!valid(observer)) return null;
    const { document } = observer;
    if (!detail) {
      // Deleted or moved out of the project since the last round: the other runs go on without it.
      const gone = fail(observer, new Error("pipeline_observation_missing"));
      observer.stopped = true;
      return gone;
    }
    if (detail.project_id !== observer.projectId || detail.document_id !== document.id
      || detail.id !== document.pipeline.id || detail.document_version_id !== document.latestVersionId) {
      return fail(observer, new Error("pipeline_observation_scope_mismatch"));
    }
    // An older terminal response must not stop an observer of newer work.
    const next = receiveUploadDocuments({ live: [document], created: [] }, [current.current.applyDetail(document, detail)]).live[0];
    observer.document = fileObservationMode(next) === "cleanup" && budget().exhausted(observer.key) ? cleanupStopped(next) : next;
    return observer.document;
  };
  const publish = (documents: (Document | null)[]) => {
    const changed = documents.filter((document): document is Document => document !== null);
    if (changed.length) current.current.receive(changed);
  };
  const finish = (settle: (observer: Observer) => Document | null) => {
    const observed = reading ?? [];
    reading = null;
    last = Date.now();
    publish(observed.map(settle));
  };
  // OPT424-035: a ReadResource, so one read at a time and none after the page is left.
  const resource = new ReadResource<Map<string, PipelineRunDetail>>({
    onData: (details) => finish((observer) => accept(observer, details.get(observer.document.pipeline.id!))),
    onError: (error) => finish((observer) => fail(observer, error)),
    poll: () => untilNext(),
  });
  const load = async (signal: AbortSignal) => {
    const due = [...observers.values()].filter(valid);
    const spent = due.filter((observer) => mode(observer) === "cleanup" && !budget().take(observer.key));
    publish(spent.map((observer) => fail(observer, new Error("pipeline_cleanup_observation_exhausted"))));
    reading = due.filter((observer) => !spent.includes(observer));
    if (!reading.length) return new Map<string, PipelineRunDetail>();
    const items = await getPipelineDetails(current.current.apiFetch, current.current.projectId,
      reading.map((observer) => observer.document.pipeline.id!), signal);
    return new Map(items.map((item) => [item.id ?? "", item]));
  };
  /** How long until the next round is due, or null when no run is left to observe. */
  function untilNext(): number | null {
    const hidden = globalThis.document.visibilityState === "hidden";
    const delays = [...observers.values()].filter(valid).flatMap((observer) => {
      try { return [fileProcessingPollDelay(observer.document.pipeline.execution, hidden)]; }
      catch (error) { publish([fail(observer, error)]); return []; }
    });
    if (!delays.length) { last = null; return null; }
    last ??= Date.now();
    return Math.max(0, last + Math.min(...delays) - Date.now());
  }
  /** Sets the timer of the next round. Repeated calls keep the due time, so frequent renders never postpone it. */
  function arrange() {
    // A read somebody still waits for sets the next round when it ends. Nobody waits any more when page access is
    // lost, the upload window opened or the documents are gone.
    if (reading?.some(valid)) return;
    if (reading) { reading = null; resource.invalidate(); }
    const delay = untilNext();
    if (delay === null) resource.invalidate();
    else resource.start(load, delay);
  }
  return { arrange, dispose: () => { reading = null; resource.dispose(); } };
}
