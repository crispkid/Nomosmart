"use client";

import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

import { listProjectDocumentsPage, type ApiFetch, type DocumentSummary } from "@/lib/api";
import type { TranslationKey } from "@/lib/i18n";
import { useReadResource } from "@/lib/useReadResource";

const TARGET_LIMIT = 50;
const SEARCH_DELAY_MS = 300;

/** Finds the document a reference points to by name; without a name it offers the latest ones (CHG-629 REFPICK629-001). */
export function ReferenceTargetPicker({ apiFetch, projectId, documentId, disabled, onSelect, t }: {
  apiFetch: ApiFetch; projectId: string; /** The document being read; it cannot be its own target. */ documentId: string;
  disabled: boolean; onSelect: (target: DocumentSummary) => void; t: (key: TranslationKey) => string;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [activeId, setActiveId] = useState<string | null>(null);
  const activeOption = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => setQuery(text.trim()), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [text]);
  const load = useCallback((signal: AbortSignal) => listProjectDocumentsPage(apiFetch, projectId, { q: query, limit: TARGET_LIMIT + 1 }, signal), [apiFetch, projectId, query]);
  const read = useReadResource(load, projectId, open && !disabled);
  const found = (read.data?.items ?? []).filter((item) => item.id !== documentId);
  const targets = found.slice(0, TARGET_LIMIT);
  const hasMore = found.length > TARGET_LIMIT || Boolean(read.data?.next_cursor);
  const activeIndex = targets.findIndex((target) => target.id === activeId);
  useEffect(() => { activeOption.current?.scrollIntoView?.({ block: "nearest" }); }, [activeIndex]);

  function close() {
    setOpen(false);
    setActiveId(null);
  }
  function select(target: DocumentSummary) {
    close();
    setText("");
    onSelect(target);
  }
  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      setOpen(true);
      if (!targets.length) return;
      const down = event.key === "ArrowDown";
      const next = activeIndex < 0 ? (down ? 0 : targets.length - 1) : (activeIndex + (down ? 1 : -1) + targets.length) % targets.length;
      setActiveId(targets[next].id);
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (open && activeIndex >= 0) select(targets[activeIndex]);
    } else if (event.key === "Escape" && open) {
      event.preventDefault();
      event.stopPropagation();
      close();
    }
  }

  const message: TranslationKey | null = read.status === "loading" ? "loadingData" : read.status === "error" ? "referencesTargetsLoadFailed"
    : !targets.length ? "referencesTargetNone" : hasMore ? "referencesTargetMore" : null;
  return (
    <div className="search-field project-permission-search-field reference-target-picker">
      <input
        aria-activedescendant={open && activeIndex >= 0 ? `${id}-${activeIndex}` : undefined}
        aria-autocomplete="list"
        aria-controls={`${id}-options`}
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-label={t("referencesAssign")}
        autoComplete="off"
        disabled={disabled}
        maxLength={200}
        onBlur={close}
        onChange={(event) => { setText(event.target.value); setOpen(true); setActiveId(null); }}
        onClick={() => setOpen(true)}
        onKeyDown={onKeyDown}
        placeholder={t("referencesTargetPlaceholder")}
        role="combobox"
        value={text}
      />
      {open ? (
        <div className="project-permission-autocomplete">
          {message ? <div aria-live="polite" className="project-permission-search-status" onPointerDown={(event) => event.preventDefault()} role="status">
            {t(message)}
            {read.status === "error" ? <> <button className="text-link" onClick={() => { void read.reload(); }} tabIndex={-1} type="button">{t("retry")}</button></> : null}
          </div> : null}
          <div aria-label={t("referencesAssign")} id={`${id}-options`} role="listbox">
            {targets.map((target, index) => (
              <button aria-selected={activeIndex === index} className={activeIndex === index ? "active" : undefined} id={`${id}-${index}`} key={target.id}
                onClick={() => select(target)} onPointerDown={(event) => event.preventDefault()} ref={activeIndex === index ? activeOption : undefined}
                role="option" tabIndex={-1} type="button">
                <strong>{target.title}</strong>
              </button>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}
