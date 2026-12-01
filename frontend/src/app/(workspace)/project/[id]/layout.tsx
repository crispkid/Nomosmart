"use client";

import { useParams } from "next/navigation";
import { EmbeddingRebuildGuard } from "@/components/projectModels/EmbeddingRebuildGuard";

// CHG-511 REEMB511-004: every project page shows the rebuild progress and stays locked while vectors are rebuilt.
export default function ProjectLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  const params = useParams<{ id: string }>();
  return <EmbeddingRebuildGuard projectId={params.id}>{children}</EmbeddingRebuildGuard>;
}
