/**
 * CHG-607 GRAPHVIEW607-001: the project graph is read and drawn one layer at a time.
 *
 * A layer has a centre (the project, a document group or a document) and its next level around it. The next level
 * starts as faint hints and becomes clear at the chunk zoom band (1.5); under each child, faint placeholders show
 * what entering it would reveal (documents of a group, chunks of a document), drawn from the child's count only.
 * A document layer draws like the single-document graph: chunks at 1.5, tags at 2, linked documents around it.
 */
import type { GraphExplorerEdge, GraphExplorerNode } from "@/components/GraphExplorer";
import type { ProjectGraphResponse } from "@/lib/api";
import { chunkGraphTitle } from "@/lib/documentGraph";

export const LAYER_REVEAL_ZOOM = 1.5;
/** Zooming in past this on a group or document (under the pointer, or selected) enters it. */
export const LAYER_ENTER_ZOOM = 2.2;
/** Neighbour reads: a document layer carries its whole version graph (chunks and tags), a group at most 50 children. */
export const DOCUMENT_LAYER_LIMIT = 500;
export const GROUP_LAYER_LIMIT = 80;
const PLACEHOLDERS_PER_CHILD = 3;
const CENTER = { x: 540, y: 320 };

export type LayerKind = "project" | "group" | "document";
export type LayerEntry = { id: string; kind: LayerKind; label: string };

export type LayerLabels = {
  chunkCount: string;
  chunkNumber: (number: number) => string;
  chunks: string;
  contains: string;
  dateRange: string;
  /** The publication range of a group (first and last publish times), in the user's locale and time zone. */
  formatRange: (first: string | null, last: string | null) => string;
  formatDate: (value: string) => string;
  document: string;
  documentCount: string;
  group: string;
  hintMore: string;
  project: string;
  publishedAt: string;
  references: string;
  supersedes: string;
  tagCount: string;
  taggedAs: string;
  tags: string;
  type: string;
  version: string;
  versionStatus: string;
};

type ApiNode = ProjectGraphResponse["nodes"][number];

function point(radius: number, angle: number, vertical = 0.66) {
  const radians = (angle * Math.PI) / 180;
  return { x: CENTER.x + Math.cos(radians) * radius, y: CENTER.y + Math.sin(radians) * radius * vertical };
}

/**
 * Positions for `count` children around the centre: concentric rings, each holding as many nodes as fit without
 * overlapping (about 180 px of ring per node). Returns the angle and horizontal radius of each child.
 */
export function ringSlots(count: number, vertical = 0.62) {
  const slots: { angle: number; radius: number }[] = [];
  let ring = 0;
  while (slots.length < count) {
    const radius = 260 + 150 * ring;
    const circumference = 2 * Math.PI * Math.sqrt((radius ** 2 + (radius * vertical) ** 2) / 2);
    const capacity = Math.max(1, Math.floor(circumference / 180));
    const take = Math.min(capacity, count - slots.length);
    const offset = ring % 2 ? 180 / Math.max(take, 1) : 0;
    for (let index = 0; index < take; index += 1) slots.push({ angle: ringAngle(index, take) + offset, radius });
    ring += 1;
  }
  return slots;
}

function ringAngle(index: number, count: number) {
  return count <= 1 ? -90 : -90 + (360 * index) / count;
}

function text(metadata: Record<string, unknown>, key: string) {
  const value = metadata[key];
  return typeof value === "string" && value.trim() ? value : null;
}

function count(metadata: Record<string, unknown>, key: string) {
  const value = metadata[key];
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function technicalId(node: ApiNode) {
  return text(node.metadata, "technical_id") ?? node.id;
}

export function nodeLayerKind(type: string): LayerKind | "chunk" | "tag" | "version" | null {
  if (type === "Project") return "project";
  if (type === "DocumentGroup") return "group";
  if (type === "Document") return "document";
  if (type === "DocumentVersion") return "version";
  if (type === "Chunk") return "chunk";
  if (type === "Tag") return "tag";
  return null;
}

/** A group's title: its publication range (the API label is the UTC fallback). */
export function groupTitle(node: ApiNode, labels: Pick<LayerLabels, "formatRange">) {
  return labels.formatRange(text(node.metadata, "first_published_at"), text(node.metadata, "last_published_at")) || node.label;
}

/** Number of items one level below a child: documents of a group, chunks of a document. */
export function childCount(node: ApiNode) {
  return node.type === "DocumentGroup" ? count(node.metadata, "document_count") : count(node.metadata, "chunk_count");
}

function referenceEdges(graph: ProjectGraphResponse, shown: Set<string>, labels: LayerLabels, sourceFor: (id: string) => string | undefined = (id) => id) {
  const edges: GraphExplorerEdge[] = [];
  graph.edges.filter((edge) => edge.type === "REFERENCES" || edge.type === "SUPERSEDES").forEach((edge) => {
    const source = sourceFor(edge.source);
    if (!source || !shown.has(source) || !shown.has(edge.target) || source === edge.target) return;
    const supersedes = edge.type === "SUPERSEDES";
    edges.push({ id: `${supersedes ? "supersedes" : "references"}-${source}-${edge.target}`, label: supersedes ? labels.supersedes : labels.references,
      relation: supersedes ? "supersedes" : "references", source, target: edge.target });
  });
  return edges;
}

function documentMeta(node: ApiNode, labels: LayerLabels) {
  const version = text(node.metadata, "version_label");
  const status = text(node.metadata, "version_status");
  const published = text(node.metadata, "published_at");
  return [
    { label: labels.chunkCount, value: String(count(node.metadata, "chunk_count")) },
    { label: labels.tagCount, value: String(count(node.metadata, "tag_count")) },
    ...(version ? [{ label: labels.version, value: version }] : []),
    ...(status ? [{ label: labels.versionStatus, value: status }] : []),
    ...(published ? [{ label: labels.publishedAt, value: labels.formatDate(published) }] : [])
  ];
}

/**
 * A project or group layer: the centre, its groups or documents, and placeholders one level further down.
 * On the first layer the children start as hints (they become clear at 1.5); an entered layer (`revealed`) shows its
 * children at once with the placeholders below them.
 */
export function buildGroupLayer(graph: ProjectGraphResponse, center: LayerEntry, labels: LayerLabels, revealed = false) {
  const revealZoom = revealed ? 1 : LAYER_REVEAL_ZOOM;
  const children = graph.nodes.filter((node) => node.type === "DocumentGroup" || node.type === "Document");
  const centerNode = graph.nodes.find((node) => node.id === center.id);
  const total = children.reduce((sum, node) => sum + (node.type === "DocumentGroup" ? count(node.metadata, "document_count") : 1), 0);
  const nodes: GraphExplorerNode[] = [{
    id: center.id,
    kind: center.kind === "project" ? "project" : "group",
    meta: [{ label: labels.documentCount, value: String(total) }],
    semanticLayer: 1,
    subtitle: center.kind === "project" ? labels.project : labels.group,
    technicalId: centerNode ? technicalId(centerNode) : center.id,
    title: center.label,
    ...CENTER
  }];
  const edges: GraphExplorerEdge[] = [];
  const placeholders = children.length > 20 ? 2 : PLACEHOLDERS_PER_CHILD;
  const slots = ringSlots(children.length);
  children.forEach((child, index) => {
    const { angle, radius } = slots[index];
    const group = child.type === "DocumentGroup";
    const below = childCount(child);
    const title = group ? groupTitle(child, labels) : child.label;
    nodes.push({
      enterable: true,
      groupCount: group ? below : undefined,
      ...(revealed ? {} : { hintUntilZoom: LAYER_REVEAL_ZOOM, revealAtZoom: LAYER_REVEAL_ZOOM }),
      id: child.id,
      kind: group ? "group" : "document",
      meta: group ? [
        { label: labels.documentCount, value: String(below) },
        { label: labels.dateRange, value: title }
      ] : documentMeta(child, labels),
      semanticLayer: 2,
      subtitle: group ? labels.group : labels.document,
      technicalId: technicalId(child),
      title,
      ...point(radius, angle, 0.62)
    });
    edges.push({ id: `${center.id}-${child.id}`, label: labels.contains, relation: "contains", showLabel: false, source: center.id, target: child.id });
    // Faint placeholders for the level below (no data is read for them).
    Array.from({ length: Math.min(below, placeholders) }).forEach((_, slot) => {
      const id = `${child.id}::hint-${slot}`;
      const spread = 9;
      nodes.push({
        enterParentId: child.id,
        ghostFromZoom: revealZoom,
        id,
        kind: group ? "document" : "chunk",
        semanticLayer: 3,
        title: labels.hintMore,
        ...point(radius + 55, angle - spread + spread * slot, 0.62)
      });
      edges.push({ id: `${child.id}-${id}`, label: labels.contains, relation: "contains", showLabel: false, source: child.id, target: id });
    });
  });
  edges.push(...referenceEdges(graph, new Set(children.map((node) => node.id)), labels));
  return { edges, nodes };
}

/** A document layer: the document, its chunks (1.5) and tags (2), and the documents it is linked with. */
export function buildDocumentLayer(graph: ProjectGraphResponse, center: LayerEntry, labels: LayerLabels) {
  const byId = new Map(graph.nodes.map((node) => [node.id, node]));
  const document = byId.get(center.id);
  const versions = new Set(graph.edges.filter((edge) => edge.source === center.id && byId.get(edge.target)?.type === "DocumentVersion").map((edge) => edge.target));
  const chunks = graph.nodes.filter((node) => node.type === "Chunk").sort((a, b) => count(a.metadata, "chunk_index") - count(b.metadata, "chunk_index"));
  const tags = graph.nodes.filter((node) => node.type === "Tag").sort((a, b) => a.label.localeCompare(b.label));
  const partners = graph.nodes.filter((node) => node.type === "Document" && node.id !== center.id);
  const nodes: GraphExplorerNode[] = [{
    id: center.id,
    kind: "document",
    meta: document ? documentMeta(document, labels) : [],
    semanticLayer: 1,
    subtitle: labels.document,
    technicalId: document ? technicalId(document) : center.id,
    title: center.label,
    ...CENTER
  }];
  const edges: GraphExplorerEdge[] = [];
  const chunkNode = new Map<string, string>();
  chunks.forEach((chunk, index) => {
    const id = `${center.id}-chunk-${chunk.id}`;
    const chunkIndex = typeof chunk.metadata.chunk_index === "number" ? chunk.metadata.chunk_index : null;
    const content = typeof chunk.metadata.content === "string" ? chunk.metadata.content : undefined;
    const display = typeof chunk.metadata.display_markdown === "string" ? chunk.metadata.display_markdown : undefined;
    const markdown = typeof chunk.metadata.markdown_content === "string" ? chunk.metadata.markdown_content : undefined;
    const contentType = text(chunk.metadata, "content_type");
    chunkNode.set(chunk.id, id);
    nodes.push({
      ...(content !== undefined ? { chunkContent: content } : {}),
      ...(display !== undefined ? { chunkDisplayMarkdown: display } : {}),
      ...(chunkIndex !== null ? { chunkIndex } : {}),
      ...(markdown !== undefined ? { chunkMarkdownContent: markdown } : {}),
      contentType: contentType === "image" || contentType === "table" || contentType === "chart" ? contentType : "text",
      id,
      kind: "chunk",
      meta: [{ label: labels.type, value: chunk.type }, { label: labels.document, value: center.label }],
      semanticLayer: 3,
      subtitle: labels.chunks,
      technicalId: technicalId(chunk),
      title: chunkGraphTitle(content, chunkIndex === null ? labels.chunks : labels.chunkNumber(chunkIndex)),
      ...point(chunks.length > 24 ? (index % 2 ? 300 : 220) : 240, ringAngle(index, chunks.length), 0.6)
    });
    edges.push({ id: `${center.id}-${id}`, label: labels.contains, relation: "contains", showLabel: false, source: center.id, target: id });
  });
  tags.forEach((tag, index) => {
    const id = `${center.id}-tag-${tag.id}`;
    nodes.push({
      id,
      kind: "tag",
      meta: [{ label: labels.type, value: tag.type }, { label: labels.document, value: center.label }],
      semanticLayer: 4,
      subtitle: labels.tags,
      technicalId: technicalId(tag),
      title: tag.label,
      ...point(400, ringAngle(index, tags.length) + 7, 0.52)
    });
  });
  graph.edges.forEach((edge) => {
    if (byId.get(edge.target)?.type !== "Tag") return;
    const tagId = `${center.id}-tag-${edge.target}`;
    const source = versions.has(edge.source) ? center.id : chunkNode.get(edge.source);
    if (source) edges.push({ id: `${source}-${tagId}`, label: labels.taggedAs, relation: "tagged_as", showLabel: false, source, target: tagId });
  });
  partners.forEach((partner, index) => {
    nodes.push({
      enterable: true,
      id: partner.id,
      kind: "document",
      meta: documentMeta(partner, labels),
      semanticLayer: 2,
      subtitle: labels.document,
      technicalId: technicalId(partner),
      title: partner.label,
      ...point(500, ringAngle(index, partners.length) + 180 / Math.max(partners.length, 2), 0.62)
    });
  });
  const shown = new Set([center.id, ...partners.map((node) => node.id), ...chunkNode.values()]);
  edges.push(...referenceEdges(graph, shown, labels, (id) => chunkNode.get(id) ?? id));
  return { edges, nodes };
}

export function buildLayer(graph: ProjectGraphResponse, center: LayerEntry, labels: LayerLabels, revealed = false) {
  return center.kind === "document" ? buildDocumentLayer(graph, center, labels) : buildGroupLayer(graph, center, labels, revealed);
}

/** The node a click or zoom on a drawn node enters: the node itself, or the parent of a placeholder. */
export function enterTargetId(nodeId: string) {
  const marker = nodeId.indexOf("::hint-");
  return marker >= 0 ? nodeId.slice(0, marker) : nodeId;
}

/** The layer entry for a node of a drawn layer, or null when it cannot be entered. */
export function layerEntryFor(graph: ProjectGraphResponse, nodeId: string, labels: Pick<LayerLabels, "formatRange">): LayerEntry | null {
  const node = graph.nodes.find((item) => item.id === nodeId);
  if (!node) return null;
  const kind = nodeLayerKind(node.type);
  if (kind !== "group" && kind !== "document") return null;
  return { id: node.id, kind, label: kind === "group" ? groupTitle(node, labels) : node.label };
}
