import type { AIModelResponse, ProjectArchiveImpactResponse } from "@/lib/api";
import { isNativeOcrModel } from "@/lib/nativeOcrModels";

/** Model ids preselected in the "new project" dialog: the default model of each type, else the first usable one. */
type ProjectModelDefaults = { chat: string; embedding: string; ocr: string; tagging: string };

const isEligible = (model: AIModelResponse) => model.is_active && !model.deleted_at;
const ofType = (type: string) => (model: AIModelResponse) => model.model_type.toLowerCase() === type;

function preferDefault(models: AIModelResponse[], usable: (model: AIModelResponse) => boolean): string {
  return (models.find((model) => model.is_default && usable(model)) ?? models.find(usable))?.id ?? "";
}

export function defaultProjectModelIds(models: AIModelResponse[]): ProjectModelDefaults {
  return {
    chat: preferDefault(models, (model) => ofType("chat")(model) && isEligible(model)),
    embedding: preferDefault(models, (model) => ofType("embedding")(model) && isEligible(model)),
    // CHG-426 REL426-013: only a native PDF OCR model can be chosen.
    ocr: preferDefault(models, (model) => ofType("ocr")(model) && isNativeOcrModel(model)),
    // CHG-510 TAGM510-002: the system default Tagging model is preselected.
    tagging: preferDefault(models, (model) => model.model_type === "Tagging" && isEligible(model)),
  };
}

/**
 * CHG-538 UIFIX538-005: the archive dialog shows an impact (and uses its lock_version) only when the impact was read
 * for the project the dialog is about; a late answer for another project is ignored.
 */
export function archiveImpactForTarget(target: { id: string } | null, impact: ProjectArchiveImpactResponse | null): ProjectArchiveImpactResponse | null {
  return target && impact && impact.project_id === target.id ? impact : null;
}

/** The API's limit on a project name, counted in characters as the backend counts them. */
export const PROJECT_NAME_LIMIT = 255;

export function projectNameLength(name: string): number {
  return [...name.trim()].length;
}
