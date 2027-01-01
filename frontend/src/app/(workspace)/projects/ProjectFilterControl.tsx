"use client";

import { SlidersHorizontal } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";
import { DropdownSelect } from "@/components/DropdownSelect";
import type { ProjectResponse } from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";

export type ProjectFilters = {
  roles: ("owner" | "editor" | "viewer")[];
  model: "all" | "complete" | "incomplete";
  pdf: "all" | ProjectResponse["pdf_model_state"];
};
export const noProjectFilters: ProjectFilters = { roles: [], model: "all", pdf: "all" };

export function activeProjectFilterCount({ roles, model, pdf }: ProjectFilters) {
  return roles.length + (model === "all" ? 0 : 1) + (pdf === "all" ? 0 : 1);
}

/** The filter button of the project list and its panel; choices apply together when the user confirms them. */
export function ProjectFilterControl({ buttonRef, filters, onApply }: { buttonRef: RefObject<HTMLButtonElement | null>; filters: ProjectFilters; onApply: (filters: ProjectFilters) => void }) {
  const { t } = useI18n();
  const [draft, setDraft] = useState<ProjectFilters | null>(null);
  const controlRef = useRef<HTMLDivElement>(null);
  const open = draft !== null;
  const count = activeProjectFilterCount(filters);

  useEffect(() => {
    if (!open) return;
    function handlePointerDown(event: PointerEvent) {
      // The options of a dropdown in the panel are drawn at the end of the page, outside the panel.
      if (event.target instanceof Element && !controlRef.current?.contains(event.target) && !event.target.closest(".app-select-options")) setDraft(null);
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      setDraft(null);
      window.requestAnimationFrame(() => buttonRef.current?.focus());
    }
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [buttonRef, open]);

  function apply(next: ProjectFilters) {
    onApply(next);
    setDraft(null);
  }

  return <div className="project-filter-control" ref={controlRef}>
    <button aria-expanded={open} className={count ? "action-button secondary project-tool-button active" : "action-button secondary project-tool-button"} onClick={() => setDraft(open ? null : filters)} ref={buttonRef} type="button"><SlidersHorizontal size={16} />{t("projectsFilter")}{count ? <span>{count}</span> : null}</button>
    {draft ? <section aria-label={t("projectsFilter")} className="project-filter-popover">
      <fieldset><legend>{t("projectsRoleFilter")}</legend>{(["owner", "editor", "viewer"] as const).map((role) => <label key={role}><input checked={draft.roles.includes(role)} onChange={() => setDraft({ ...draft, roles: draft.roles.includes(role) ? draft.roles.filter((value) => value !== role) : [...draft.roles, role] })} type="checkbox" /><span>{t(`projectsRole_${role}`)}</span></label>)}</fieldset>
      <fieldset><legend>{t("projectsModelFilter")}</legend>{(["all", "complete", "incomplete"] as const).map((state) => <label key={state}><input checked={draft.model === state} name="project-model-filter" onChange={() => setDraft({ ...draft, model: state })} type="radio" /><span>{t(`projectsModelFilter_${state}`)}</span></label>)}</fieldset>
      <label><span>{t("projectsPdfFilter")}</span><DropdownSelect onChange={(event) => setDraft({ ...draft, pdf: event.target.value as ProjectFilters["pdf"] })} value={draft.pdf}><option value="all">{t("projectsModelFilter_all")}</option>{(["configured", "not_configured", "invalid"] as const).map((state) => <option key={state} value={state}>{t(`projectsPdfModel_${state}`)}</option>)}</DropdownSelect></label>
      <footer><button className="text-link" onClick={() => apply(noProjectFilters)} type="button">{t("projectsClearFilters")}</button><button className="action-button" onClick={() => apply(draft)} type="button">{t("projectsApplyFilters")}</button></footer>
    </section> : null}
  </div>;
}
