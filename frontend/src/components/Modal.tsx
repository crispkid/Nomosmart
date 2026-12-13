"use client";

import type { HTMLAttributes, ReactNode, RefObject } from "react";
import { useModalFocus } from "@/components/useModalFocus";

type ModalProps = Omit<HTMLAttributes<HTMLElement>, "role" | "className" | "children"> & {
  /** Esc handler; each dialog keeps its own close rules (for example, ignore while busy). */
  onEscape: () => void;
  /** Called when the pointer goes down on the backdrop itself, not on the dialog. */
  onBackdropMouseDown?: () => void;
  role?: "dialog" | "alertdialog";
  /** Classes of the dialog container, e.g. `modal-panel create-project-modal`. */
  className: string;
  /** `modal-backdrop` or `system-modal-backdrop`, optionally followed by a modifier class. */
  backdropClassName?: `${"modal-backdrop" | "system-modal-backdrop"}${"" | ` ${string}`}`;
  /** The caller's own handle on the dialog element (for example, to focus a control after a confirmation closes). */
  dialogRef?: RefObject<HTMLElement | null>;
  children: ReactNode;
};

/**
 * Shared dialog shell (OPT424-032, D424-20). Mount it only while the dialog is
 * open: it renders the backdrop and the modal container and runs
 * {@link useModalFocus} (focus moves in, Tab stays inside, Esc calls
 * `onEscape`, focus returns to the opener on close). Header and body stay with
 * the caller, so existing classes and layout are unchanged.
 */
export function Modal({ onEscape, onBackdropMouseDown, role = "dialog", className, backdropClassName = "modal-backdrop", dialogRef: callerRef, children, ...section }: ModalProps) {
  const dialogRef = useModalFocus(true, onEscape);
  const setDialog = (element: HTMLElement | null) => {
    dialogRef.current = element;
    if (callerRef) callerRef.current = element;
  };
  return <div className={backdropClassName} onMouseDown={onBackdropMouseDown ? (event) => { if (event.target === event.currentTarget) onBackdropMouseDown(); } : undefined} role="presentation">
    <section {...section} aria-modal="true" className={className} ref={setDialog} role={role} tabIndex={-1}>{children}</section>
  </div>;
}
