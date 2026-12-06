// CSV517-001: exported text opens in spreadsheet programs as text, never as a formula (OWASP CSV injection).
const FORMULA_PREFIXES = ["=", "+", "-", "@", "\t", "\r"];
const PLAIN_NUMBER = /^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;

/** Prefix a single quote when the text would start a formula; plain numbers such as "-3" stay. */
export function spreadsheetText(value: string): string {
  return FORMULA_PREFIXES.some((prefix) => value.startsWith(prefix)) && !PLAIN_NUMBER.test(value) ? `'${value}` : value;
}

/** One quoted CSV cell with formula-safe text. */
export function csvCell(value: string): string {
  return `"${spreadsheetText(value).replaceAll('"', '""')}"`;
}

/** A BOM-prefixed CSV document: the header row as given, then one line of quoted cells per row, joined with "\n". */
export function csvDocument(headers: readonly string[], rows: readonly (readonly string[])[]): string {
  return `\uFEFF${headers.join(",")}\n${rows.map((row) => row.map(csvCell).join(",")).join("\n")}`;
}
