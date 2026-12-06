"use client";

import "./globals.css";
import { RecoveryScreen } from "@/components/RecoveryScreen";
import { useLoadedDictionary } from "@/components/LocaleProvider";
import { htmlLangForLocale, useI18n } from "@/lib/i18nClient";

export default function GlobalError() {
  const { locale } = useI18n();
  // The global error page replaces the root layout, so it loads its own dictionary (I18NSPLIT538-001).
  useLoadedDictionary(locale);
  return <html lang={htmlLangForLocale(locale)}><body><RecoveryScreen kind="global" /></body></html>;
}
