"use client";

import { useI18n } from "@/lib/i18nClient";

export type Affected = { names: string[]; others: number };

/** DOC-004: the projects that use this document, shown before its status or its active version changes. */
export function AffectedProjects({ affected }: { affected?: Affected }) {
  const { t, format } = useI18n();
  if (!affected || (!affected.names.length && !affected.others)) return null;
  return <div className="affected-projects">
    <strong>{t("projectImportAffectedProjects")}</strong>
    <ul>
      {affected.names.map((name, index) => <li key={`${name}-${index}`}>{name}</li>)}
      {affected.others ? <li>{format("projectImportAffectedOthers", { count: affected.others })}</li> : null}
    </ul>
  </div>;
}
