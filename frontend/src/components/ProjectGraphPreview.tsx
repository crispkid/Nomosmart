"use client";

import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useParams } from "next/navigation";
import { useGraphSourceBinding } from "@/lib/useGraphSourceBinding";
import { useAuth } from "@/components/AuthProvider";
import { GraphExplorer } from "@/components/GraphExplorer";
import { getProjectGraph, getProjectGraphNeighbors, type ProjectGraphResponse } from "@/lib/api";
import { formatDateMinute, formatDateRange } from "@/lib/dateFormat";
import { useI18n } from "@/lib/i18nClient";
import { useReadResource } from "@/lib/useReadResource";
import {
  buildLayer, DOCUMENT_LAYER_LIMIT, enterTargetId, GROUP_LAYER_LIMIT, LAYER_ENTER_ZOOM, layerEntryFor,
  type LayerEntry, type LayerLabels
} from "@/lib/projectGraphLayers";

/** CHG-495: the explorer does not draw document versions, so the "of M nodes" total leaves them out too. */
function graphNodeTotal(graph: ProjectGraphResponse) {
  if (typeof graph.total_node_count !== "number") return null;
  return Math.max(0, graph.total_node_count - (graph.node_type_counts?.DocumentVersion ?? 0));
}

/** Edges to document versions are counted by the API but never drawn; the drawn graph is one version edge per document. */
function graphEdgeTotal(graph: ProjectGraphResponse) {
  if (typeof graph.total_edge_count !== "number") return null;
  return Math.max(0, graph.total_edge_count - (graph.node_type_counts?.DocumentVersion ?? 0));
}

const notReadyCodes = ["graph_projection_not_ready", "graph_identity_conflict"];

/**
 * CHG-607 GRAPHVIEW607-001: the project graph, one layer at a time. The first layer is the project with its groups
 * (or documents) as faint hints; zooming in on a group or document (or clicking it, or Enter) opens it, the path bar
 * goes back to any earlier layer, and zooming all the way out returns to the previous one. Layers already read on this
 * page are kept, so going back never repeats a request.
 */
export function ProjectGraphPreview() {
  const params = useParams<{ id?: string }>();
  const { apiFetch, authReady } = useAuth();
  const { format, locale, t } = useI18n();
  const labels = useMemo(() => layerLabels(t, format, locale), [format, locale, t]);
  const scopeRef = useRef<string | null>(null);
  useLayoutEffect(() => { scopeRef.current = authReady ? params?.id ?? null : null; return () => { scopeRef.current = null; }; }, [authReady, params?.id, apiFetch]);
  const projectId = params?.id ?? null;
  const readGraph = useCallback((signal: AbortSignal) => getProjectGraph(apiFetch, projectId!, 120, signal), [apiFetch, projectId]);
  const graphRead = useReadResource<ProjectGraphResponse>(readGraph, projectId, authReady && Boolean(projectId));
  const readError = graphRead.error as (Error & { status?: number; code?: string }) | undefined;
  // Layers below the first one, per project; and every layer already read (CHG-538 FEREQ538-001 neighbour cache).
  const [path, setPath] = useState<{ projectId: string; entries: LayerEntry[] } | null>(null);
  const [layers, setLayers] = useState<Record<string, ProjectGraphResponse>>({});
  const [enteringId, setEnteringId] = useState<string | null>(null);
  const [expansionNotReady, setExpansionNotReady] = useState<string | null>(null);
  // CHG-538 UIFIX538-013: a failed expansion says so (it is not the same as a node without neighbors).
  const [expansionError, setExpansionError] = useState<{ projectId: string; nodeId: string } | null>(null);

  const top = authReady && graphRead.data?.project_id === projectId ? graphRead.data : null;
  const hiddenByExpansion = expansionNotReady !== null && expansionNotReady === projectId;
  const projectNode = top?.nodes.find((node) => node.type === "Project");
  const projectEntry: LayerEntry | null = projectId ? { id: projectNode?.id ?? projectId, kind: "project", label: projectNode?.label || t("graphLegendProject") } : null;
  const entries = path && path.projectId === projectId ? path.entries : [];
  const current = entries.at(-1) ?? projectEntry;
  const currentGraph = hiddenByExpansion || !top ? null : entries.length ? layers[`${projectId}:${current?.id}`] ?? null : top;
  const graphStatus: "empty" | "error" | "not-ready" | "forbidden" | "live" | "loading" = hiddenByExpansion ? "not-ready"
    : graphRead.status === "loading" ? "loading"
    : graphRead.status === "error" ? (readError?.status === 403 ? "forbidden" : notReadyCodes.includes(readError?.code ?? "") ? "not-ready" : "error")
    : graphRead.data?.nodes.length ? "live" : "empty";

  function openLayer(entry: LayerEntry) {
    if (!projectId) return;
    setPath((value) => ({ projectId, entries: [...(value && value.projectId === projectId ? value.entries : []), entry] }));
  }

  function enterNode(nodeId: string) {
    if (!authReady || !projectId || !currentGraph || graphStatus !== "live" || enteringId) return;
    const entry = layerEntryFor(currentGraph, enterTargetId(nodeId), labels);
    if (!entry || entry.id === current?.id) return;
    setExpansionError(null);
    const cacheKey = `${projectId}:${entry.id}`;
    if (layers[cacheKey]) {
      openLayer(entry);
      return;
    }
    setEnteringId(entry.id);
    getProjectGraphNeighbors(apiFetch, projectId, entry.id, entry.kind === "document" ? DOCUMENT_LAYER_LIMIT : GROUP_LAYER_LIMIT).then((layer) => {
      if (scopeRef.current !== projectId || layer.project_id !== projectId) return;
      setLayers((value) => ({ ...value, [cacheKey]: layer }));
      openLayer(entry);
    }).catch((error: { code?: string }) => {
      if (scopeRef.current !== projectId) return;
      if (notReadyCodes.includes(error.code ?? "")) setExpansionNotReady(projectId);
      else setExpansionError({ projectId, nodeId: entry.id });
    }).finally(() => setEnteringId((value) => value === entry.id ? null : value));
  }

  function exitLayer() {
    if (!projectId || !entries.length) return;
    setExpansionError(null);
    setPath({ projectId, entries: entries.slice(0, -1) });
  }

  function selectPath(index: number) {
    if (!projectId) return;
    setExpansionError(null);
    setPath({ projectId, entries: entries.slice(0, index) });
  }

  const graph = useMemo(() => currentGraph && current ? buildLayer(currentGraph, current, labels, entries.length > 0) : { edges: [], nodes: [] },
    [current, currentGraph, entries.length, labels]);

  const binding = useGraphSourceBinding(currentGraph);
  const statusLabel = enteringId
    ? t("graphLayerLoading")
    : graphStatus === "live" && currentGraph?.truncated
      ? format("graphProjectTruncatedStatus", { limit: currentGraph.node_limit, nodes: graph.nodes.length })
      : graphStatus === "live"
        ? t("graphLayerEnterHint")
        : graphStatus === "empty"
          ? t("graphProjectEmptyStatus")
          : graphStatus === "forbidden"
            ? t("graphProjectForbiddenStatus")
            : graphStatus === "loading"
              ? t("graphProjectLoadingStatus")
              : graphStatus === "not-ready" ? t("graphProjectionNotReady") : t("graphProjectUnavailableStatus");
  const layerPath = projectEntry && graphStatus === "live" ? [projectEntry, ...entries].map((entry) => ({ id: entry.id, label: entry.label })) : undefined;

  return (
    <GraphExplorer
      actionError={expansionError && expansionError.projectId === projectId && graphStatus === "live" ? t("graphExpandFailed") : undefined}
      edges={graph.edges}
      emptyMessage={statusLabel}
      enterZoom={LAYER_ENTER_ZOOM}
      filterable
      fixedPositions={current?.kind !== "document"}
      layerPath={layerPath}
      layoutBinding={binding}
      layoutScope={projectId ? `project/${projectId}/${current?.id ?? ""}` : undefined}
      nodes={graph.nodes}
      onEnterNode={enterNode}
      onExitLayer={entries.length ? exitLayer : undefined}
      onLayerPathSelect={selectPath}
      onNodeSelect={(nodeId) => { if (graph.nodes.find((node) => node.id === nodeId && (node.enterable || node.enterParentId))) enterNode(nodeId); }}
      scopeLabel={t("graphExplorerProjectScope")}
      statusLabel={statusLabel}
      title={t("graphExplorerTitle")}
      totals={top ? { edgeCount: graphEdgeTotal(top), nodeCount: graphNodeTotal(top), typeCounts: top.node_type_counts, updatedAt: top.updated_at } : undefined}
    />
  );
}

type Translate = ReturnType<typeof useI18n>["t"];
type Format = ReturnType<typeof useI18n>["format"];
type Locale = ReturnType<typeof useI18n>["locale"];

function layerLabels(t: Translate, format: Format, locale: Locale): LayerLabels {
  return {
    chunkCount: t("graphExplorerChunkCount"),
    chunkNumber: (number) => format("graphExplorerChunkNumber", { number }),
    chunks: t("graphLegendChunk"),
    contains: t("graphRelationChunked"),
    dateRange: t("graphLayerDateRange"),
    formatDate: (value) => formatDateMinute(value, locale),
    formatRange: (first, last) => formatDateRange(first, last, locale),
    document: t("graphLegendDocument"),
    documentCount: t("graphLayerDocumentCount"),
    group: t("graphExplorerGroup"),
    hintMore: t("graphLayerHintMore"),
    project: t("graphLegendProject"),
    publishedAt: t("graphLayerPublishedAt"),
    references: t("graphRelationReferences"),
    supersedes: t("graphRelationSupersedes"),
    tagCount: t("graphExplorerTagCount"),
    taggedAs: t("graphRelationTaggedAs"),
    tags: t("graphLegendTag"),
    type: t("graphDetailType"),
    version: t("graphExplorerVersion"),
    versionStatus: t("graphExplorerVersionStatus")
  };
}
