"use client";

import { Loader2 } from "lucide-react";
import { useI18n } from "@/lib/i18nClient";

/** LAZY538-001: shown while a feature loaded on demand (chat test, graph) downloads its code. */
export function LazyLoading() {
  const { t } = useI18n();
  return <div className="empty-state compact" role="status"><Loader2 aria-hidden="true" className="spin" size={24} /><p>{t("loadingData")}</p></div>;
}
