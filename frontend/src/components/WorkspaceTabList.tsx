"use client";

import { useRef, type ReactNode } from "react";
import { tabIndexForKey } from "@/lib/workspaceNavigation";

export type WorkspaceTab<T extends string> = { id: T; label: ReactNode };

/** Element ids that tie a tab list to the one panel it controls: `tabId` for the panel's aria-labelledby, `panelId` for the panel. */
export function workspaceTabIds(groupId: string, active: string): { tabId: string; panelId: string } {
  return { tabId: `${groupId}-${active}`, panelId: `${groupId}-panel` };
}

/**
 * UIFIX552-003: a `ws-tabs` tab list with the approval workbench keyboard pattern. Only the selected tab is in the
 * Tab order; ArrowLeft/ArrowRight (wrapping), Home and End select a tab and move focus to it. Every tab controls the
 * same panel, which the caller renders with `id={panelId}`, `role="tabpanel"` and `aria-labelledby={tabId}`.
 */
export function WorkspaceTabList<T extends string>({ active, className, groupId, label, onSelect, tabs }: {
  active: T; className?: string; groupId: string; label: string; onSelect: (id: T) => void; tabs: readonly WorkspaceTab<T>[];
}) {
  const refs = useRef<Array<HTMLButtonElement | null>>([]);
  const { panelId } = workspaceTabIds(groupId, active);
  return <div aria-label={label} className={className ? `ws-tabs ${className}` : "ws-tabs"} role="tablist">
    {tabs.map((tab, index) => <button aria-controls={panelId} aria-selected={active === tab.id} className="ws-tab" id={workspaceTabIds(groupId, tab.id).tabId} key={tab.id}
      onClick={() => onSelect(tab.id)} onKeyDown={event => {
        const next = tabIndexForKey(event.key, index, tabs.length);
        if (next === null) return;
        event.preventDefault(); onSelect(tabs[next].id); refs.current[next]?.focus();
      }} ref={node => { refs.current[index] = node; }} role="tab" tabIndex={active === tab.id ? 0 : -1} type="button">{tab.label}</button>)}
  </div>;
}
