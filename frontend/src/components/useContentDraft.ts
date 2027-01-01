"use client";

import { useEffect, useRef, useState } from "react";
import { Extension } from "@tiptap/core";
import { useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { Table, TableCell, TableHeader, TableRow } from "@tiptap/extension-table";
import { Markdown } from "@tiptap/markdown";
import { preserveSource, sourceDocument, type SourceDocument } from "@/lib/contentEditorSource";

const SourceIdentity = Extension.create({ name: "contentSourceIdentity", addGlobalAttributes() {
  return [{ types: ["paragraph", "heading", "bulletList", "orderedList", "blockquote", "codeBlock", "table", "horizontalRule"],
    attributes: { contentSourceId: { default: null, rendered: false } } }];
} });

/** The text being edited, shared by the formatted editor and the raw text field. `initial` is null until it is read. */
export function useContentDraft({ initial, editable, label }: { initial: string | null; editable: boolean; label: string }) {
  const [draft, setDraft] = useState("");
  const [mode, setMode] = useState<"rich" | "text">("text");
  const [warning, setWarning] = useState(false);
  const [conversionError, setConversionError] = useState(false);
  const documentRef = useRef<SourceDocument | null>(null);
  const readyRef = useRef(false);
  const editor = useEditor({ immediatelyRender: false, extensions: [
    StarterKit.configure({ link: { openOnClick: false, autolink: false } }),
    Table.configure({ resizable: false }), TableCell.extend({ content: "paragraph" }), TableHeader.extend({ content: "paragraph" }),
    TableRow, SourceIdentity, Markdown,
  ], editable: false, editorProps: { attributes: { class: "content-edit-rich", "aria-label": label } },
    onUpdate: ({ editor: current }) => {
      if (!readyRef.current || !documentRef.current || !current.markdown) return;
      try { setDraft(preserveSource(documentRef.current, current.getJSON(), current.markdown)); setConversionError(false); }
      catch { setConversionError(true); }
    }
  });

  useEffect(() => {
    if (initial === null || !editor?.markdown || readyRef.current) return;
    const initialize = () => {
      const parsed = sourceDocument(initial, editor.markdown!);
      documentRef.current = parsed;
      if (parsed) { editor.commands.setContent(parsed.json, { emitUpdate: false }); setMode("rich"); }
      else { setMode("text"); setWarning(true); }
      readyRef.current = true;
    };
    // Initialization is driven by the asynchronously loaded source/editor,
    // rather than a synchronous cascading render from the effect body.
    const task = requestAnimationFrame(initialize);
    return () => cancelAnimationFrame(task);
  }, [initial, editor]);

  // Locking is not an edit: without `false` Tiptap reports an update, and the formatted editor, which still
  // holds the text from before the raw edits, would overwrite the draft as soon as a save starts.
  useEffect(() => { editor?.setEditable(editable, false); }, [editor, editable]);

  function switchMode(next: "rich" | "text") {
    if (!editor?.markdown || conversionError) return;
    if (next === "rich") {
      const parsed = sourceDocument(draft, editor.markdown);
      if (!parsed) { setWarning(true); return; }
      documentRef.current = parsed;
      editor.commands.setContent(parsed.json, { emitUpdate: false });
      setWarning(false);
    }
    setMode(next);
  }

  return { draft, setDraft, mode, switchMode, warning, conversionError, editor, documentRef };
}
