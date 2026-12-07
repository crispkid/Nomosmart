import type { TranslationKey } from "@/lib/i18n";

/**
 * UIFIX541-004: every model type the product supports, in one order with one name each;
 * shared by model management and the model-usage report filter.
 */
export const MODEL_TYPE_OPTIONS: ReadonlyArray<readonly [value: string, label: TranslationKey]> = [
  ["Chat", "labelChat"],
  ["Embedding", "reportModelTypeEmbedding"],
  ["OCR", "labelPdfRecognition"],
  ["Judge", "reportModelTypeJudge"],
  ["Tagging", "labelTagging"],
  ["Reranker", "labelReranker"],
];
