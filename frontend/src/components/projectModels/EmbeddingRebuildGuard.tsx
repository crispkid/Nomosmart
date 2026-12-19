"use client";

import { useCallback, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { LoaderCircle, Lock, MessageSquareText, RefreshCw } from "lucide-react";
import { useAuth } from "@/components/AuthProvider";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { getProjectEmbeddingRebuild, type EmbeddingRebuildRun, type ProjectEmbeddingRebuildStatus } from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";
import { formatDateTime } from "@/lib/dateFormat";
import { formatCount } from "@/lib/numberFormat";
import { useReadResource } from "@/lib/useReadResource";

const RUNNING_POLL_MS = 3000; // D511-11: progress is polled every 3 s while a rebuild runs; no push channel.
const IDLE_POLL_MS = 15000;

/** Percent done of the current phase (CHG-610 RBPROG610-001), kept below 100 until the run has finished. */
export function rebuildPercent(run: Pick<EmbeddingRebuildRun, "done_versions" | "total_versions" | "status" | "phase" | "filled_chunks" | "total_chunks">) {
  if (run.status === "succeeded") return 100;
  if (run.phase === "backfilling") return run.total_chunks ? Math.min(99, Math.floor(((run.filled_chunks ?? 0) / run.total_chunks) * 100)) : 99;
  if (run.phase === "switching") return 99;
  if (!run.total_versions) return 0;
  return Math.min(99, Math.floor((run.done_versions / run.total_versions) * 100));
}

const PHASE_LABELS = { building: "rebuildPhaseBuilding", switching: "rebuildPhaseSwitching", backfilling: "rebuildPhaseBackfilling" } as const;

/** The rebuild progress: bar, counts, who started it and when (REEMB511-004). */
export function EmbeddingRebuildProgress({ run }: { run: EmbeddingRebuildRun }) {
  const { t, format, locale } = useI18n();
  const percent = rebuildPercent(run);
  return <div className="embedding-rebuild-progress">
    <div className="embedding-rebuild-bar" role="progressbar" aria-label={t("rebuildProgressLabel")} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
      <span style={{ width: `${percent}%` }} />
    </div>
    {run.phase ? <p className="field-note">{t(PHASE_LABELS[run.phase])}</p> : null}
    <p><strong>{percent}%</strong> · {run.phase === "backfilling"
      ? format("rebuildProgressChunks", { done: formatCount(run.filled_chunks ?? 0), total: formatCount(run.total_chunks ?? 0) })
      : format("rebuildProgressCount", { done: formatCount(run.done_versions), total: formatCount(run.total_versions) })}</p>
    <p className="field-note">{format("rebuildProgressBy", { name: run.requested_by_name ?? "-", time: formatDateTime(run.started_at ?? run.queued_at, locale) })}</p>
  </div>;
}

/**
 * CHG-511 REEMB511-004: while a project's vectors are rebuilt its pages are locked for everyone. The page stays
 * visible but inert under a progress panel; the backend refuses the same writes with 409. CHG-610 RBQA610-001:
 * questions keep working, so the panel leads to the chat tab, which stays usable under a progress banner.
 */
export function EmbeddingRebuildGuard({ projectId, children }: { projectId: string; children: React.ReactNode }) {
  const { apiFetch } = useAuth();
  const { t } = useI18n();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const chatPage = pathname === `/project/${projectId}/import` && (searchParams.get("tab") === "chat" || searchParams.has("chat_version_id"));
  const seenRunning = useRef<string | null>(null);
  const shown = useRef<string | null>(null);
  const [openedAt] = useState(() => Date.now());
  const [finished, setFinished] = useState<EmbeddingRebuildRun | null>(null);
  const read = useCallback((signal: AbortSignal) => getProjectEmbeddingRebuild(apiFetch, projectId, signal), [apiFetch, projectId]);
  const status = useReadResource<ProjectEmbeddingRebuildStatus>(read, `embedding-rebuild:${projectId}`, true, {
    keepData: true,
    poll: (result) => ("data" in result && result.data.running ? RUNNING_POLL_MS : IDLE_POLL_MS),
    onData: (data) => {
      const latest = data.latest;
      if (data.running && latest) { seenRunning.current = latest.id; return; }
      // A run seen running, or one that finished after this page opened (a short run can start and end between two reads).
      const endedHere = latest?.completed_at ? new Date(latest.completed_at).getTime() >= openedAt : false;
      if (latest && latest.id !== shown.current && (latest.id === seenRunning.current || endedHere)) {
        seenRunning.current = null;
        shown.current = latest.id;
        setFinished(latest);
      }
    },
  });
  const run = status.data?.running ? status.data.latest : null;
  const locked = Boolean(run) && !chatPage;
  return <div className="embedding-rebuild-scope">
    {finished ? <RebuildResult run={finished} onClose={() => setFinished(null)} /> : null}
    {run && chatPage ? <FeedbackMessage tone="info" title={t("rebuildChatBannerTitle")}>
      <p>{t("rebuildChatBannerBody")}</p>
      <EmbeddingRebuildProgress run={run} />
    </FeedbackMessage> : null}
    <div className={locked ? "embedding-rebuild-locked" : undefined} inert={locked} aria-hidden={locked ? true : undefined}>{children}</div>
    {run && locked ? <div className="embedding-rebuild-overlay" role="alertdialog" aria-modal="true" aria-labelledby="embedding-rebuild-lock-title">
      <section className="panel embedding-rebuild-panel">
        <h2 id="embedding-rebuild-lock-title"><Lock aria-hidden="true" size={18} />{t("rebuildLockTitle")}</h2>
        <p>{t("rebuildLockExplain")}</p>
        {run.status === "queued" ? <p className="field-note"><LoaderCircle aria-hidden="true" className="spin" size={16} /> {t("rebuildQueued")}</p> : null}
        <EmbeddingRebuildProgress run={run} />
        <div className="modal-actions"><Link className="action-button secondary" href={`/project/${projectId}/import?tab=chat`} scroll={false}>
          <MessageSquareText aria-hidden="true" size={16} />{t("rebuildGoToChat")}</Link></div>
      </section>
    </div> : null}
  </div>;
}

function RebuildResult({ run, onClose }: { run: EmbeddingRebuildRun; onClose: () => void }) {
  const { t, format } = useI18n();
  if (run.status === "succeeded") {
    return <FeedbackMessage tone="success" title={t("rebuildDoneTitle")} actions={<button className="action-button secondary" type="button" onClick={() => window.location.reload()}><RefreshCw size={16} />{t("rebuildReload")}</button>}>
      {format("rebuildDoneBody", { count: formatCount(run.total_versions) })}
    </FeedbackMessage>;
  }
  return <FeedbackMessage tone="error" title={t("rebuildFailedTitle")} actions={<button className="action-button secondary" type="button" onClick={onClose}>{t("close")}</button>}>
    {format("rebuildFailedBody", { code: run.error_code ?? "-" })}
  </FeedbackMessage>;
}
