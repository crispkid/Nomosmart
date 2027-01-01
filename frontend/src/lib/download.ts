/**
 * CHG-538 UIFIX538-016: save a Blob as a file. The object URL is released only after the download has started;
 * Safari reads the URL after the click returns, so an immediate revoke can cancel the download.
 */
export const DOWNLOAD_URL_RELEASE_MS = 40_000;

export function saveBlobAs(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = "noopener";
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), DOWNLOAD_URL_RELEASE_MS);
}

/** Save CSV text (already including any BOM) as a UTF-8 `.csv` download. */
export function saveCsvFile(content: string, filename: string): void {
  saveBlobAs(new Blob([content], { type: "text/csv;charset=utf-8" }), filename);
}

/** `part-part-YYYY-MM-DD.csv` with the user's own date; characters that file systems refuse become `_`. */
export function datedCsvName(parts: string[], now = new Date()): string {
  const day = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map((value) => String(value).padStart(2, "0")).join("-");
  return `${[...parts, day].join("-").replace(/[\\/:*?"<>|\p{Cc}]/gu, "_")}.csv`;
}
