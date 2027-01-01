"use client";

import { Archive, ArrowRight } from "lucide-react";
import Link from "next/link";
import type { Translate } from "./importDocumentModel";

/** PROJECT-004: an archived project's address says so and leads to the archived list. */
export function ArchivedProjectState({ t }: { t: Translate }) {
  return (
    <section aria-labelledby="archived-project-title" className="forbidden-state state-card" role="status">
      <span className="state-card-icon tone-neutral"><Archive aria-hidden="true" size={24} /></span>
      <h2 id="archived-project-title">{t("projectArchivedTitle")}</h2>
      <p className="state-card-description">{t("projectsArchivedNote")}</p>
      <div className="state-card-actions"><Link className="action-button" href="/projects?tab=archived">{t("projectArchivedOpenList")}<ArrowRight aria-hidden="true" size={16} /></Link></div>
    </section>
  );
}
