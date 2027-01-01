/** The API's limit on a prompt, counted in characters as the backend counts them (an emoji or a rare character is one). */
export const PROMPT_LIMIT = 8000;

export function promptLength(content: string): number {
  return Array.from(content).length;
}
